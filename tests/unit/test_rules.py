from dataclasses import replace

import pytest

from spendnudge.domain.models import Kind
from spendnudge.domain.rules import AlertCandidate, Rule, RuleConfig, RuleInput, evaluate

BUDGET = 1500000  # Rs 15,000

# 13:30 IST on 28 Nov, processed one minute later.
BASE = RuleInput(
    transaction_id=7,
    amount_paise=41200,
    kind=Kind.SPEND,
    category="food_delivery",
    status="confirmed",
    review_reason=None,
    merchant="ZOMATO",
    occurred_at="2026-11-28T08:00:00Z",
    now="2026-11-28T08:01:00Z",
    month_spent_paise=41200,
    budget_paise=None,
    food_orders_today=1,
    sent_thresholds=frozenset(),
)


def keys(**changes) -> list[str]:
    return [c.key for c in evaluate(replace(BASE, **changes), RuleConfig())]


def test_ordinary_payment_raises_nothing():
    assert keys() == []


@pytest.mark.parametrize(
    ("spent", "expected"),
    [
        (749999, []),
        (750000, ["budget_threshold:2026-11:50"]),
        (1200000, ["budget_threshold:2026-11:80"]),
        (1500000, ["budget_threshold:2026-11:100"]),
        (2100000, ["budget_threshold:2026-11:100"]),
    ],
)
def test_budget_thresholds(spent, expected):
    assert keys(month_spent_paise=spent, budget_paise=BUDGET) == expected


def test_jumping_past_several_thresholds_sends_only_the_highest():
    assert keys(month_spent_paise=1275000, budget_paise=BUDGET) == ["budget_threshold:2026-11:80"]


def test_threshold_is_not_resent_and_lower_ones_never_follow_a_higher_one():
    assert keys(month_spent_paise=1275000, budget_paise=BUDGET, sent_thresholds=frozenset({80})) == []
    assert keys(month_spent_paise=900000, budget_paise=BUDGET, sent_thresholds=frozenset({80})) == []


def test_next_threshold_still_fires_after_a_lower_one():
    changes = {"month_spent_paise": 1215000, "budget_paise": BUDGET, "sent_thresholds": frozenset({50})}
    assert keys(**changes) == ["budget_threshold:2026-11:80"]


def test_no_budget_means_no_budget_alert():
    assert keys(month_spent_paise=9000000, budget_paise=None) == []


def test_budget_month_is_the_ist_month():
    # 00:15 IST on 1 Dec is 18:45 UTC on 30 Nov.
    changes = {
        "category": "shopping",
        "occurred_at": "2026-11-30T18:45:00Z",
        "now": "2026-11-30T18:46:00Z",
        "month_spent_paise": 750000,
        "budget_paise": BUDGET,
    }
    assert keys(**changes) == ["budget_threshold:2026-12:50"]


def test_second_food_order_in_an_ist_day():
    assert keys(food_orders_today=2) == ["food_delivery_2nd:2026-11-28"]
    assert keys(food_orders_today=3) == ["food_delivery_2nd:2026-11-28"]


def test_second_order_rule_is_only_for_food_delivery():
    assert keys(category="eating_out", food_orders_today=2) == []


@pytest.mark.parametrize(
    ("occurred_at", "expected"),
    [
        ("2026-11-28T17:29:00Z", []),  # 22:59 IST
        ("2026-11-28T17:30:00Z", ["late_night:2026-11-28"]),  # 23:00 IST
        ("2026-11-28T18:28:00Z", ["late_night:2026-11-28"]),  # 23:58 IST
        ("2026-11-28T22:29:00Z", ["late_night:2026-11-28"]),  # 03:59 IST on 29 Nov, same night
        ("2026-11-28T22:30:00Z", []),  # 04:00 IST
    ],
)
def test_late_night_window_is_ist_and_keyed_by_night(occurred_at, expected):
    assert keys(occurred_at=occurred_at, now=occurred_at) == expected


def test_late_night_rule_is_only_for_food_delivery():
    assert keys(category="groceries", occurred_at="2026-11-28T18:00:00Z", now="2026-11-28T18:00:00Z") == []


@pytest.mark.parametrize(("amount", "expected"), [(99999, []), (100000, ["large_spend:7"])])
def test_large_single_spend(amount, expected):
    assert keys(amount_paise=amount, category="shopping") == expected


def test_large_spend_counts_an_unreviewed_payment():
    changes = {
        "amount_paise": 150000,
        "category": None,
        "status": "needs_review",
        "review_reason": "llm_unavailable",
    }
    assert keys(**changes) == ["large_spend:7"]


def test_person_to_person_awaiting_review_is_deferred():
    changes = {
        "amount_paise": 150000,
        "category": None,
        "status": "needs_review",
        "review_reason": "person_to_person",
        "month_spent_paise": 1500000,
        "budget_paise": BUDGET,
    }
    assert keys(**changes) == []


def test_large_limit_is_configurable():
    candidates = evaluate(replace(BASE, amount_paise=50000), RuleConfig(large_spend_paise=50000))
    assert [c.key for c in candidates] == ["large_spend:7"]


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "rejected"},
        {"kind": Kind.REFUND, "amount_paise": -150000},
        {"kind": Kind.SELF_TRANSFER, "category": None, "amount_paise": 500000},
        {"kind": Kind.CARD_BILL_PAYMENT, "category": None, "amount_paise": 500000},
    ],
)
def test_only_live_spends_raise_alerts(changes):
    assert (
        keys(**{"month_spent_paise": 1500000, "budget_paise": BUDGET, "food_orders_today": 2, **changes})
        == []
    )


def test_alert_more_than_an_hour_after_receipt_is_suppressed():
    late = {"amount_paise": 150000, "category": "shopping"}
    assert keys(**late, now="2026-11-28T09:00:00Z") == ["large_spend:7"]
    assert keys(**late, now="2026-11-28T09:01:00Z") == []


def test_one_payment_can_trigger_every_rule_in_a_fixed_order():
    # 23:30 IST, second food order of the day, Rs 1,200, takes the month past 80%.
    candidates = evaluate(
        replace(
            BASE,
            amount_paise=120000,
            occurred_at="2026-11-28T18:00:00Z",
            now="2026-11-28T18:00:00Z",
            month_spent_paise=1250000,
            budget_paise=BUDGET,
            food_orders_today=2,
        ),
        RuleConfig(),
    )
    assert candidates == [
        AlertCandidate(Rule.BUDGET_THRESHOLD, "budget_threshold:2026-11:80", threshold=80),
        AlertCandidate(Rule.FOOD_DELIVERY_2ND, "food_delivery_2nd:2026-11-28"),
        AlertCandidate(Rule.LATE_NIGHT, "late_night:2026-11-28"),
        AlertCandidate(Rule.LARGE_SPEND, "large_spend:7"),
    ]
