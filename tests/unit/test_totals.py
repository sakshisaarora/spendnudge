import pytest

from spendnudge.domain.totals import SpendRow, Summary, budget_percent, food_orders, summarize


def row(amount: int, kind: str = "spend", category: str | None = None, status: str = "confirmed") -> SpendRow:
    return SpendRow(amount_paise=amount, kind=kind, category=category, status=status)


def test_counts_spend_and_refunds_and_keeps_unreviewed_separate():
    summary = summarize(
        [
            row(41200, category="food_delivery"),
            row(29900, category="food_delivery"),
            row(-29900, kind="refund", category="food_delivery"),
            row(25000, category="eating_out"),
            row(89900, status="needs_review"),
        ]
    )
    assert summary == Summary(
        total_paise=156100,
        payments=4,
        by_category=(("food_delivery", 41200), ("eating_out", 25000)),
        unreviewed_paise=89900,
        unreviewed_count=1,
    )


def test_rejected_and_uncounted_kinds_are_ignored():
    summary = summarize(
        [
            row(5000, category="groceries", status="rejected"),
            row(200000, kind="self_transfer"),
            row(500000, kind="card_bill_payment"),
            row(3000000, kind="income"),
        ]
    )
    assert summary == Summary(0, 0, (), 0, 0)


def test_category_netted_to_zero_by_a_refund_is_dropped():
    summary = summarize([row(29900, category="shopping"), row(-29900, kind="refund", category="shopping")])
    assert (summary.total_paise, summary.by_category, summary.payments) == (0, (), 1)


def test_unreviewed_refund_reduces_the_unreviewed_amount():
    summary = summarize(
        [row(50000, status="needs_review"), row(-20000, kind="refund", status="needs_review")]
    )
    assert (summary.unreviewed_paise, summary.unreviewed_count, summary.payments) == (30000, 2, 1)


def test_equal_categories_are_ordered_by_name():
    summary = summarize([row(10000, category="transport"), row(10000, category="bills")])
    assert summary.by_category == (("bills", 10000), ("transport", 10000))


def test_empty_period():
    assert summarize([]) == Summary(0, 0, (), 0, 0)


@pytest.mark.parametrize(
    ("spent", "budget", "percent"),
    [
        (1230000, 1500000, 82),
        (1500000, 1500000, 100),
        (1600000, 1500000, 106),
        (0, 1500000, 0),
        (-500, 1500000, 0),
        (1230000, None, None),
    ],
)
def test_budget_percent_rounds_down(spent, budget, percent):
    assert budget_percent(spent, budget) == percent


def test_food_orders_counts_live_food_delivery_spends_only():
    rows = [
        row(41200, category="food_delivery"),
        row(29900, category="food_delivery"),
        row(-29900, kind="refund", category="food_delivery"),
        row(41200, category="food_delivery", status="rejected"),
        row(25000, category="eating_out"),
        row(89900, status="needs_review"),
    ]
    assert food_orders(rows) == 2


def test_food_orders_on_an_empty_day():
    assert food_orders([]) == 0
