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
from spendnudge.domain.ist import ist_day_bounds
from spendnudge.domain.models import COUNTED_KINDS, Category, CategoryResult, Kind, LlmCall, ReviewReason
from spendnudge.domain.money import format_rupees
from spendnudge.domain.redaction import find_account_label, redact
from spendnudge.notify.base import Notifier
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
    """Background step: stored message -> transaction -> confirmation.

    Never raises; failures are recorded on the message.
    """
    conn = connect(db_path)
    try:
        stored = _process(conn, message_id, settings, categorizer)
    except Exception as exc:
        logger.exception("processing failed", extra={"fields": {"message_id": message_id}})
        repo.mark_message_failed(conn, message_id, type(exc).__name__)
        return
    finally:
        conn.close()
    if stored is not None:
        notifier.send(confirmation_text(stored))


@dataclass(frozen=True)
class StoredTransaction:
    amount_paise: int
    kind: Kind
    merchant: str | None
    category: str | None
    parse_method: str
    needs_review: bool


def confirmation_text(txn: StoredTransaction) -> str:
    merchant = txn.merchant or "unknown merchant"
    if txn.kind is Kind.REFUND:
        head = f"Refund {format_rupees(-txn.amount_paise)} from {merchant}"
    else:
        head = f"{format_rupees(txn.amount_paise)} {'to' if txn.needs_review else 'at'} {merchant}"
    if txn.needs_review or txn.category is None:
        return f"{head}: unreviewed"
    label = txn.category.replace("_", " ")
    return f"{head}: {label}" + (" (guessed)" if txn.parse_method == "llm" else "")


def _process(
    conn: sqlite3.Connection, message_id: int, settings: Settings, categorizer: Categorizer
) -> StoredTransaction | None:
    """Returns the stored transaction when it counts toward spend, so the caller confirms it."""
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
        repo.insert_transaction(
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
    if kind not in COUNTED_KINDS:
        return None
    return StoredTransaction(
        amount_paise=amount,
        kind=kind,
        merchant=parsed.merchant,
        category=category,
        parse_method=parse_method,
        needs_review=reason is not None,
    )
