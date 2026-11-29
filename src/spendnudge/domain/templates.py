"""Every user-facing sentence. Rules decide when to speak; these only decide how it reads."""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from spendnudge.domain.ist import IST, TIMESTAMP_FORMAT
from spendnudge.domain.models import Category, Kind, ReviewReason
from spendnudge.domain.money import format_rupees
from spendnudge.domain.review import SAME_PAYMENT, SELF_TRANSFER
from spendnudge.domain.rules import AlertCandidate, Rule, RuleInput
from spendnudge.domain.totals import Summary, budget_percent

# A stored transaction row (or any mapping with the same column names).
Txn = Mapping[str, Any]

UNKNOWN_MERCHANT = "unknown merchant"
ALREADY_ANSWERED = "Already answered."
NOT_OFFERED = "That option is not available for this payment."


def label(category: str) -> str:
    return category.replace("_", " ")


CHOICE_LABELS = {
    **{c.value: label(c.value).capitalize() for c in Category},
    SELF_TRANSFER: "My own transfer",
    SAME_PAYMENT: "Same payment",
}


def _amount(txn: Txn) -> str:
    return format_rupees(abs(txn["amount_paise"]))


def _merchant(txn: Txn) -> str:
    return txn["merchant_raw"] or UNKNOWN_MERCHANT


def _category_head(txn: Txn) -> str:
    if txn["kind"] == Kind.REFUND:
        return f"Refund {_amount(txn)} from {_merchant(txn)}"
    return f"{_amount(txn)} at {_merchant(txn)}"


def confirmation_text(txn: Txn) -> str:
    return f"{_category_head(txn)}: {label(txn['category'])}" + (
        " (guessed)" if txn["parse_method"] == "llm" else ""
    )


def review_question(txn: Txn) -> str:
    if txn["review_reason"] == ReviewReason.POSSIBLE_DUPLICATE:
        return (
            f"{_amount(txn)} at {_merchant(txn)} may already be logged. "
            "Same payment, or pick a category if it was a second one."
        )
    if txn["kind"] == Kind.REFUND:
        return f"Refund {_amount(txn)} from {_merchant(txn)}, what was it for?"
    return f"{_amount(txn)} to {_merchant(txn)}, what was this?"


def answer_text(txn: Txn, choice: str) -> str:
    if choice == SELF_TRANSFER:
        return f"{_amount(txn)} to {_merchant(txn)}: your own transfer, not counted"
    if choice == SAME_PAYMENT:
        return f"{_amount(txn)} at {_merchant(txn)}: same payment, removed from totals"
    return f"{_category_head(txn)}: {label(choice)} (saved)"


def summary_text(title: str, summary: Summary, *, budget_paise: int | None = None, with_budget: bool) -> str:
    """'/today' shows the payment count; '/month' shows progress against the monthly budget."""
    total = format_rupees(summary.total_paise)
    if with_budget:
        percent = budget_percent(summary.total_paise, budget_paise)
        if percent is None:
            head = f"{title}: {total}. No budget set: /budget 15000"
        else:
            head = f"{title}: {total} of {format_rupees(budget_paise)} budget ({percent}%)"
    elif not (summary.payments or summary.unreviewed_count or summary.by_category):
        head = f"{title}: nothing logged yet."
    else:
        plural = "" if summary.payments == 1 else "s"
        head = f"{title}: {total} across {summary.payments} payment{plural}"
    lines = [head]
    lines += [f"{label(category)} {format_rupees(paise)}" for category, paise in summary.by_category]
    if summary.unreviewed_count:
        waiting = f"{summary.unreviewed_count} waiting, /review"
        lines.append(f"unreviewed {format_rupees(summary.unreviewed_paise)} ({waiting})")
    return "\n".join(lines)


def alert_text(candidate: AlertCandidate, txn: RuleInput, *, roast: bool) -> str:
    """Roast mode is playful about money and habits only, never about body or health."""
    amount = format_rupees(txn.amount_paise)
    merchant = txn.merchant or UNKNOWN_MERCHANT
    local = datetime.strptime(txn.occurred_at, TIMESTAMP_FORMAT).replace(tzinfo=UTC).astimezone(IST)

    if candidate.rule is Rule.BUDGET_THRESHOLD:
        spent, budget = format_rupees(txn.month_spent_paise), format_rupees(txn.budget_paise)
        if roast:
            tally = f"({spent} of {budget})"
            return {
                50: f"Half the budget is gone already. Your wallet has filed a complaint. {tally}",
                80: f"80% of the budget is gone. The rest of the month will be very quiet. {tally}",
                100: f"Budget: finished. {spent} of {budget}. Your future self would like a word.",
            }[candidate.threshold]
        if candidate.threshold == 100:
            return f"You have reached your {budget} budget for {local:%B} ({spent} spent)."
        return f"Heads up: you have used {candidate.threshold}% of your {budget} budget ({spent} spent)."
    if candidate.rule is Rule.FOOD_DELIVERY_2ND:
        if roast:
            return f"Order number two today. {merchant} is starting to recognise you. ({amount})"
        return f"Second food order today: {amount} at {merchant}."
    if candidate.rule is Rule.LATE_NIGHT:
        if roast:
            return (
                f"{local:%H:%M} and the app is open again. "
                f"The kitchen closed, your wallet did not. ({amount} at {merchant})"
            )
        return f"Late-night order at {local:%H:%M}: {amount} at {merchant}."
    if roast:
        return f"{amount} in one go at {merchant}. Bold move."
    return f"Large spend: {amount} at {merchant}."


def _roast_closing(month: Summary, budget_paise: int | None) -> str:
    percent = budget_percent(month.total_paise, budget_paise)
    if percent is None:
        return "No budget, no limits, no idea."
    if percent >= 100:
        return "Over budget. The wallet has left the chat."
    if percent >= 50:
        return "The budget is sweating."
    return "Still under half the budget. Suspiciously responsible."


def daily_report_text(
    now: str, today: Summary, month: Summary, *, budget_paise: int | None, open_reviews: int, roast: bool
) -> str:
    """22:00 IST report: today in full, the month's budget line, and how many payments await an answer."""
    local = datetime.strptime(now, TIMESTAMP_FORMAT).replace(tzinfo=UTC).astimezone(IST)
    month_line = summary_text(f"{local:%B}", month, budget_paise=budget_paise, with_budget=True).splitlines()[
        0
    ]
    lines = [f"Daily report, {local:%d %b}", summary_text("Today", today, with_budget=False), month_line]
    if open_reviews:
        plural = "" if open_reviews == 1 else "s"
        lines.append(f"{open_reviews} payment{plural} awaiting review: /review")
    if roast:
        lines.append(_roast_closing(month, budget_paise))
    return "\n".join(lines)
