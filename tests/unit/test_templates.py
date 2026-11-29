from dataclasses import replace

import pytest

from spendnudge.domain.models import Kind
from spendnudge.domain.rules import AlertCandidate, Rule, RuleInput
from spendnudge.domain.templates import alert_text

# 23:30 IST on 28 Nov.
TXN = RuleInput(
    transaction_id=7,
    amount_paise=41200,
    kind=Kind.SPEND,
    category="food_delivery",
    status="confirmed",
    review_reason=None,
    merchant="ZOMATO",
    occurred_at="2026-11-28T18:00:00Z",
    now="2026-11-28T18:00:00Z",
    month_spent_paise=1215000,
    budget_paise=1500000,
    food_orders_today=2,
    sent_thresholds=frozenset(),
)

BUDGET_50 = AlertCandidate(Rule.BUDGET_THRESHOLD, "budget_threshold:2026-11:50", threshold=50)
BUDGET_80 = AlertCandidate(Rule.BUDGET_THRESHOLD, "budget_threshold:2026-11:80", threshold=80)
BUDGET_100 = AlertCandidate(Rule.BUDGET_THRESHOLD, "budget_threshold:2026-11:100", threshold=100)
FOOD_2ND = AlertCandidate(Rule.FOOD_DELIVERY_2ND, "food_delivery_2nd:2026-11-28")
LATE = AlertCandidate(Rule.LATE_NIGHT, "late_night:2026-11-28")
LARGE = AlertCandidate(Rule.LARGE_SPEND, "large_spend:7")
ALL = [BUDGET_50, BUDGET_80, BUDGET_100, FOOD_2ND, LATE, LARGE]


@pytest.mark.parametrize(
    ("candidate", "text"),
    [
        (BUDGET_50, "Heads up: you have used 50% of your Rs 15,000 budget (Rs 12,150 spent)."),
        (BUDGET_80, "Heads up: you have used 80% of your Rs 15,000 budget (Rs 12,150 spent)."),
        (BUDGET_100, "You have reached your Rs 15,000 budget for November (Rs 12,150 spent)."),
        (FOOD_2ND, "Second food order today: Rs 412 at ZOMATO."),
        (LATE, "Late-night order at 23:30: Rs 412 at ZOMATO."),
        (LARGE, "Large spend: Rs 412 at ZOMATO."),
    ],
)
def test_gentle_wording(candidate, text):
    assert alert_text(candidate, TXN, roast=False) == text


@pytest.mark.parametrize(
    ("candidate", "text"),
    [
        (
            BUDGET_50,
            "Half the budget is gone already. Your wallet has filed a complaint. (Rs 12,150 of Rs 15,000)",
        ),
        (
            BUDGET_80,
            "80% of the budget is gone. The rest of the month will be very quiet. (Rs 12,150 of Rs 15,000)",
        ),
        (BUDGET_100, "Budget: finished. Rs 12,150 of Rs 15,000. Your future self would like a word."),
        (FOOD_2ND, "Order number two today. ZOMATO is starting to recognise you. (Rs 412)"),
        (
            LATE,
            "23:30 and the app is open again. The kitchen closed, your wallet did not. (Rs 412 at ZOMATO)",
        ),
        (LARGE, "Rs 412 in one go at ZOMATO. Bold move."),
    ],
)
def test_roast_wording(candidate, text):
    assert alert_text(candidate, TXN, roast=True) == text


def test_missing_merchant_reads_naturally():
    assert (
        alert_text(LARGE, replace(TXN, merchant=None), roast=False)
        == "Large spend: Rs 412 at unknown merchant."
    )


@pytest.mark.parametrize("roast", [False, True])
@pytest.mark.parametrize("candidate", ALL)
def test_wording_never_mentions_body_or_health(candidate, roast):
    text = alert_text(candidate, TXN, roast=roast).lower()
    banned = ("fat", "weight", "calorie", "diet", "health", "body", "belly", "sleep", "junk", "gym")
    assert not [word for word in banned if word in text]
