import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from spendnudge.config import Settings
from spendnudge.domain.classify import (
    classify_kind,
    is_person_to_person,
    normalize_merchant,
    structural_review_reason,
)
from spendnudge.domain.dedupe import message_hmac
from spendnudge.domain.filters import FilterReason, classify_sms
from spendnudge.domain.ist import ist_day_bounds, ist_month, ist_month_bounds
from spendnudge.domain.models import COUNTED_KINDS, Category, CategoryResult, Kind, LlmCall, ReviewReason
from spendnudge.domain.redaction import find_account_label, redact
from spendnudge.domain.review import resolve, review_choices
from spendnudge.domain.rules import RuleConfig, RuleInput, evaluate
from spendnudge.domain.templates import (
    ALREADY_ANSWERED,
    CHOICE_LABELS,
    NOT_OFFERED,
    alert_text,
    answer_text,
    confirmation_text,
    review_question,
)
from spendnudge.domain.totals import food_orders, summarize
from spendnudge.notify.base import Button, Buttons, Notifier
from spendnudge.parsers.chat import parse_chat
from spendnudge.parsers.registry import parse_sms
from spendnudge.storage import repository as repo
from spendnudge.storage.db import connect, utc_now

logger = logging.getLogger(__name__)

Categorizer = Callable[[str], CategoryResult]


def no_llm(merchant: str) -> CategoryResult:
    """Categorizer used when no LLM is configured: every unknown merchant goes to review."""
    return CategoryResult(None, ReviewReason.LLM_UNAVAILABLE)


class UnparseableMessage(Exception):
    pass


class IngestStatus(StrEnum):
    RECEIVED = "received"
    FILTERED = "filtered"
    DUPLICATE = "duplicate"


@dataclass(frozen=True)
class IngestResult:
    status: IngestStatus
    message_id: int


def ingest_sms(conn: sqlite3.Connection, text: str, settings: Settings, received_at: str) -> IngestResult:
    """Fast, deterministic part of /sms: everything that needs the original text, then store redacted."""
    dedupe_hmac = message_hmac(text, settings.dedupe_hmac_key.get_secret_value())
    reason = classify_sms(text)
    account_label = find_account_label(text, settings.account_labels)
    redacted = redact(text, otp=reason is FilterReason.OTP)

    stored = repo.insert_message(
        conn,
        source="sms",
        redacted_text=redacted,
        dedupe_hmac=dedupe_hmac,
        account_label=account_label,
        received_at=received_at,
        status="filtered" if reason else "received",
        filter_reason=reason.value if reason else None,
    )
    if not stored.is_new:
        status = IngestStatus.DUPLICATE
    elif reason:
        status = IngestStatus.FILTERED
    else:
        status = IngestStatus.RECEIVED
    fields = {"message_id": stored.id, "status": status.value}
    if reason:
        fields["filter_reason"] = reason.value
    logger.info("sms ingested", extra={"fields": fields})
    return IngestResult(status=status, message_id=stored.id)


def ingest_chat(
    conn: sqlite3.Connection,
    text: str,
    settings: Settings,
    *,
    chat_id: int,
    telegram_message_id: int,
    received_at: str,
) -> IngestResult:
    """Store a manual entry already accepted by `parse_chat`; Telegram redelivering it is a duplicate."""
    stored = repo.insert_message(
        conn,
        source="chat",
        redacted_text=redact(text),
        dedupe_hmac=message_hmac(
            f"tg:{chat_id}:{telegram_message_id}", settings.dedupe_hmac_key.get_secret_value()
        ),
        account_label=None,
        received_at=received_at,
        status="received",
        filter_reason=None,
    )
    status = IngestStatus.RECEIVED if stored.is_new else IngestStatus.DUPLICATE
    logger.info("chat ingested", extra={"fields": {"message_id": stored.id, "status": status.value}})
    return IngestResult(status=status, message_id=stored.id)


def process_message(
    db_path: Path, message_id: int, settings: Settings, categorizer: Categorizer, notifier: Notifier
) -> None:
    """Background step: stored message -> transaction -> confirmation or review question -> alerts.

    Never raises; failures are recorded on the message.
    """
    conn = connect(db_path)
    try:
        try:
            transaction_id = _process(conn, message_id, settings, categorizer)
        except Exception as exc:
            logger.exception("processing failed", extra={"fields": {"message_id": message_id}})
            repo.mark_message_failed(conn, message_id, type(exc).__name__)
            return
        if transaction_id is None:
            return
        notify_transaction(notifier, repo.get_transaction(conn, transaction_id))
        alert_ids = raise_alerts_safely(conn, transaction_id, settings)
        deliver_alerts(conn, notifier, alert_ids)
    finally:
        conn.close()


def rule_config(settings: Settings) -> RuleConfig:
    return RuleConfig(
        large_spend_paise=settings.large_spend_rupees * 100,
        late_night_start_hour=settings.late_night_start_hour,
        late_night_end_hour=settings.late_night_end_hour,
    )


def raise_alerts(conn: sqlite3.Connection, transaction_id: int, settings: Settings, now: str) -> list[int]:
    """Run the rules for one transaction and store any new alerts as pending; returns their ids."""
    txn = repo.get_transaction(conn, transaction_id)
    day_start, day_end = ist_day_bounds(txn["occurred_at"])
    month_start, month_end = ist_month_bounds(txn["occurred_at"])
    preferences = repo.get_settings(conn)
    facts = RuleInput(
        transaction_id=transaction_id,
        amount_paise=txn["amount_paise"],
        kind=Kind(txn["kind"]),
        category=txn["category"],
        status=txn["status"],
        review_reason=txn["review_reason"],
        merchant=txn["merchant_raw"],
        occurred_at=txn["occurred_at"],
        now=now,
        month_spent_paise=summarize(repo.spend_rows(conn, month_start, month_end)).total_paise,
        budget_paise=preferences["monthly_budget_paise"],
        food_orders_today=food_orders(repo.spend_rows(conn, day_start, day_end)),
        sent_thresholds=repo.created_budget_thresholds(conn, ist_month(txn["occurred_at"])),
    )
    candidates = evaluate(facts, rule_config(settings))
    if not candidates:
        return []
    roast = bool(preferences["roast_mode"])
    with conn:
        ids = [
            repo.insert_alert(
                conn,
                key=c.key,
                rule=c.rule.value,
                transaction_id=transaction_id,
                body=alert_text(c, facts, roast=roast),
                now=now,
            )
            for c in candidates
        ]
    return [alert_id for alert_id in ids if alert_id is not None]


def raise_alerts_safely(conn: sqlite3.Connection, transaction_id: int, settings: Settings) -> list[int]:
    """The transaction is already stored; a rules bug must not mark the message as failed."""
    try:
        return raise_alerts(conn, transaction_id, settings, utc_now())
    except Exception:
        logger.exception("alert rules failed", extra={"fields": {"transaction_id": transaction_id}})
        return []


def deliver_alerts(conn: sqlite3.Connection, notifier: Notifier, alert_ids: list[int]) -> int:
    """Send pending alerts and mark them sent; a failed send stays pending for the resend sweep."""
    delivered = 0
    for alert_id in alert_ids:
        alert = repo.get_alert(conn, alert_id)
        if alert is None or alert["status"] != "pending":
            continue
        # Outside any DB transaction: a slow Telegram call must not hold the write lock.
        sent = notifier.send(alert["body"])
        with conn:
            if sent:
                repo.mark_alert_sent(conn, alert_id, utc_now())
            else:
                repo.record_alert_failure(conn, alert_id)
        delivered += sent
        fields = {"alert_id": alert_id, "rule": alert["rule"], "sent": sent}
        logger.info("alert delivery", extra={"fields": fields})
    return delivered


def notify_transaction(notifier: Notifier, txn: sqlite3.Row) -> bool:
    if txn["status"] == "needs_review":
        return notifier.send(*review_prompt(txn))
    return notifier.send(confirmation_text(txn))


REVIEW_CALLBACK_PREFIX = "r"


def review_callback(transaction_id: int, choice: str) -> str:
    """Button payload; Telegram allows at most 64 bytes."""
    return f"{REVIEW_CALLBACK_PREFIX}:{transaction_id}:{choice}"


def parse_review_callback(data: str) -> tuple[int, str] | None:
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != REVIEW_CALLBACK_PREFIX or not parts[1].isdigit():
        return None
    return int(parts[1]), parts[2]


def review_prompt(txn: sqlite3.Row) -> tuple[str, Buttons]:
    choices = review_choices(ReviewReason(txn["review_reason"]), Kind(txn["kind"]))
    buttons = [Button(CHOICE_LABELS[c], review_callback(txn["id"], c)) for c in choices]
    return review_question(txn), [buttons[i : i + 2] for i in range(0, len(buttons), 2)]


@dataclass(frozen=True)
class ReviewAnswer:
    applied: bool
    text: str
    alert_ids: tuple[int, ...] = ()


def answer_review(
    conn: sqlite3.Connection, transaction_id: int, choice: str, settings: Settings
) -> ReviewAnswer:
    """Apply a review button tap; repeated, stale or forged taps change nothing.

    Rules run again on the answered transaction: a category can make it a second food order, and a
    person-to-person payment answered as spending was deferred until now.
    """
    txn = repo.get_transaction(conn, transaction_id)
    if txn is None or txn["status"] != "needs_review":
        return ReviewAnswer(False, ALREADY_ANSWERED)
    resolution = resolve(ReviewReason(txn["review_reason"]), Kind(txn["kind"]), choice)
    if resolution is None:
        return ReviewAnswer(False, NOT_OFFERED)
    with conn:
        applied = repo.apply_review_answer(
            conn,
            transaction_id,
            status=resolution.status,
            kind=resolution.kind.value,
            category=resolution.category.value if resolution.category else None,
            keeps_duplicate_link=resolution.keeps_duplicate_link,
        )
        if applied and resolution.remember_alias and txn["merchant_norm"]:
            repo.upsert_alias(conn, txn["merchant_norm"], resolution.category.value, "user", utc_now())
    if not applied:
        return ReviewAnswer(False, ALREADY_ANSWERED)
    logger.info("review answered", extra={"fields": {"transaction_id": transaction_id, "choice": choice}})
    alert_ids = raise_alerts_safely(conn, transaction_id, settings)
    return ReviewAnswer(True, answer_text(txn, choice), tuple(alert_ids))


def _process(
    conn: sqlite3.Connection, message_id: int, settings: Settings, categorizer: Categorizer
) -> int | None:
    """Returns the new transaction's id when it counts toward spend, so the caller notifies about it."""
    message = repo.get_message(conn, message_id)
    if message is None or message["status"] not in ("received", "failed"):
        return None
    if repo.has_transaction(conn, message_id):
        with conn:
            repo.set_message_status(conn, message_id, "processed")
        return None

    parse = parse_chat if message["source"] == "chat" else parse_sms
    parsed = parse(message["redacted_text"])
    if parsed is None:
        raise UnparseableMessage

    if parsed.reference_no and repo.reference_exists(conn, parsed.reference_no):
        with conn:
            repo.set_message_status(conn, message_id, "duplicate")
        logger.info("duplicate reference", extra={"fields": {"message_id": message_id}})
        return None

    kind = classify_kind(
        parsed, message["redacted_text"], own_names=settings.own_names, own_vpas=settings.own_vpas
    )
    reason = structural_review_reason(parsed, kind, is_person_to_person(parsed, kind))
    amount = -parsed.amount_paise if kind is Kind.REFUND else parsed.amount_paise
    merchant_norm = normalize_merchant(parsed.merchant) if parsed.merchant else None
    occurred_at = message["received_at"]

    duplicate_of = None
    if kind in COUNTED_KINDS:
        start, end = ist_day_bounds(occurred_at)
        duplicate_of = repo.find_near_duplicate(
            conn,
            other_source="chat" if message["source"] == "sms" else "sms",
            amount_paise=amount,
            direction=parsed.direction.value,
            start_utc=start,
            end_utc=end,
        )
        if duplicate_of is not None:
            reason = ReviewReason.POSSIBLE_DUPLICATE

    category: str | None = None
    parse_method = "regex"
    cache_llm_alias = False
    llm_calls: tuple[LlmCall, ...] = ()
    if kind in COUNTED_KINDS and merchant_norm:
        category = repo.find_alias(conn, merchant_norm)
        # A remembered answer is how a person-to-person payee stops being asked about.
        if category and reason is ReviewReason.PERSON_TO_PERSON:
            reason = None
        if category is None and reason is None:
            result = categorizer(parsed.merchant)
            llm_calls = result.calls
            if result.category is Category.OTHER:
                reason = ReviewReason.LLM_OTHER
            elif result.category is not None:
                category, parse_method, cache_llm_alias = result.category.value, "llm", True
            else:
                reason = result.failure or ReviewReason.LLM_INVALID

    if reason:
        confidence = "low"
    elif parse_method == "llm":
        confidence = "medium"
    else:
        confidence = "high"

    with conn:
        transaction_id = repo.insert_transaction(
            conn,
            {
                "message_id": message_id,
                "amount_paise": amount,
                "direction": parsed.direction.value,
                "kind": kind.value,
                "category": category,
                "merchant_raw": parsed.merchant,
                "merchant_norm": merchant_norm or None,
                "reference_no": parsed.reference_no,
                "parser": parsed.parser,
                "parse_method": parse_method,
                "confidence": confidence,
                "status": "needs_review" if reason else "confirmed",
                "review_reason": reason.value if reason else None,
                "duplicate_of": duplicate_of,
                "occurred_at": occurred_at,
            },
        )
        now = utc_now()
        for call in llm_calls:
            repo.insert_llm_call(conn, message_id, call, now)
        if cache_llm_alias:
            repo.upsert_alias(conn, merchant_norm, category, "llm", now)
        repo.set_message_status(conn, message_id, "processed")
    logger.info(
        "message processed",
        extra={"fields": {"message_id": message_id, "kind": kind.value, "review_reason": reason}},
    )
    return transaction_id if kind in COUNTED_KINDS else None
