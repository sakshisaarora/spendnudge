from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from spendnudge.domain.ist import IST, TIMESTAMP_FORMAT
from spendnudge.domain.models import Kind
from spendnudge.domain.totals import budget_percent

BUDGET_THRESHOLDS = (50, 80, 100)
# A nudge delivered long after the payment is noise; the payment still shows in the daily report.
STALE_AFTER = timedelta(minutes=60)


class Rule(StrEnum):
    BUDGET_THRESHOLD = "budget_threshold"
    FOOD_DELIVERY_2ND = "food_delivery_2nd"
    LATE_NIGHT = "late_night"
    LARGE_SPEND = "large_spend"


@dataclass(frozen=True)
class RuleConfig:
    large_spend_paise: int = 100000
    late_night_start_hour: int = 23
    late_night_end_hour: int = 4


@dataclass(frozen=True)
class RuleInput:
    """One stored transaction plus the facts the rules need, gathered by the caller."""

    transaction_id: int
    amount_paise: int
    kind: Kind
    category: str | None
    status: str
    review_reason: str | None
    merchant: str | None
    occurred_at: str
    now: str
    month_spent_paise: int
    budget_paise: int | None
    food_orders_today: int
    sent_thresholds: frozenset[int]


@dataclass(frozen=True)
class AlertCandidate:
    rule: Rule
    key: str
    threshold: int | None = None


def _utc(timestamp: str) -> datetime:
    return datetime.strptime(timestamp, TIMESTAMP_FORMAT).replace(tzinfo=UTC)


def evaluate(txn: RuleInput, config: RuleConfig) -> list[AlertCandidate]:
    """Alerts this transaction earns. Keys make re-running safe: the store creates each key once."""
    if txn.kind is not Kind.SPEND or txn.status == "rejected":
        return []
    # It may turn out to be a self-transfer; rules run again when the review is answered.
    if txn.status == "needs_review" and txn.review_reason == "person_to_person":
        return []
    if _utc(txn.now) - _utc(txn.occurred_at) > STALE_AFTER:
        return []

    local = _utc(txn.occurred_at).astimezone(IST)
    candidates: list[AlertCandidate] = []

    percent = budget_percent(txn.month_spent_paise, txn.budget_paise)
    reached = [t for t in BUDGET_THRESHOLDS if percent is not None and percent >= t]
    if reached:
        top = reached[-1]
        if not any(sent >= top for sent in txn.sent_thresholds):
            key = f"{Rule.BUDGET_THRESHOLD}:{local:%Y-%m}:{top}"
            candidates.append(AlertCandidate(Rule.BUDGET_THRESHOLD, key, threshold=top))

    if txn.category == "food_delivery":
        if txn.food_orders_today >= 2:
            candidates.append(
                AlertCandidate(Rule.FOOD_DELIVERY_2ND, f"{Rule.FOOD_DELIVERY_2ND}:{local:%Y-%m-%d}")
            )
        if local.hour >= config.late_night_start_hour or local.hour < config.late_night_end_hour:
            # After midnight still belongs to the evening it started, so one night gives one nudge.
            night = local - timedelta(days=1) if local.hour < config.late_night_end_hour else local
            candidates.append(AlertCandidate(Rule.LATE_NIGHT, f"{Rule.LATE_NIGHT}:{night:%Y-%m-%d}"))

    if txn.amount_paise >= config.large_spend_paise:
        candidates.append(AlertCandidate(Rule.LARGE_SPEND, f"{Rule.LARGE_SPEND}:{txn.transaction_id}"))
    return candidates
