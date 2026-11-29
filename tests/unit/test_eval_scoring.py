from collections import Counter

from eval.run_eval import Observed, ParserRow, Ratio, score
from spendnudge.domain.models import LlmCall


def call(outcome: str = "ok", cost: int | None = 0, latency: int = 800) -> LlmCall:
    tokens = (120, 10) if outcome == "ok" else (None, None)
    return LlmCall("gemini-3.5-flash-lite", 1, *tokens, cost if outcome == "ok" else None, latency, outcome)


def payment(id_, kind="spend", category=None, review=False, merchant="M", amount=10000, direction="debit"):
    return {
        "id": id_,
        "filtered": None,
        "amount_paise": amount,
        "direction": direction,
        "kind": kind,
        "merchant": merchant,
        "category": category,
        "review": review,
    }


def kept(
    parser, kind="spend", category=None, review=False, merchant="M", amount=10000, direction="debit", calls=()
):
    return Observed(None, amount, direction, kind, merchant, category, review, parser, tuple(calls))


FILTERED_OTP = Observed("otp", None, None, None, None, None, False, None, ())
FILTERED_PROMO = Observed("promo", None, None, None, None, None, False, None, ())

PAIRS = [
    # Right on everything, categorized by the LLM.
    (payment("a", category="food_delivery"), kept("icici", category="food_delivery", calls=[call(cost=15)])),
    # A shop sent to review, and the amount misread.
    (payment("b", category="food_delivery", amount=45900), kept("icici", review=True, amount=45000)),
    # A person correctly sent to review.
    (payment("c", review=True), kept("icici", review=True)),
    # Confident and wrong: the one outcome the system must avoid.
    (
        payment("d", category="shopping", merchant="MYNTRA"),
        kept(
            "hdfc",
            category="entertainment",
            merchant="MYNTRA",
            calls=[call("rate_limited", latency=300), call(cost=20, latency=1000)],
        ),
    ),
    ({"id": "e", "filtered": "otp"}, FILTERED_OTP),
    # A promo the filter let through.
    ({"id": "f", "filtered": "promo"}, kept("generic")),
    # A real payment the filter dropped.
    (payment("g", category="entertainment"), FILTERED_PROMO),
    (payment("h", kind="income", direction="credit"), kept("hdfc", kind="income", direction="credit")),
]


def test_filter_precision_and_recall_treat_payment_as_positive():
    report = score(PAIRS)
    assert (report.messages, report.payments) == (8, 6)
    assert report.filter_precision == Ratio(5, 6)
    assert report.filter_recall == Ratio(5, 6)


def test_parse_and_kind_are_scored_on_payments_that_got_through():
    report = score(PAIRS)
    assert report.parse == Ratio(4, 5)
    assert report.kind == Ratio(5, 5)


def test_category_accuracy_counts_only_automatic_decisions_and_reports_silent_errors():
    report = score(PAIRS)
    assert report.category_auto == Ratio(1, 2)
    assert report.category_coverage == Ratio(2, 3)
    assert report.silent_errors == ["d"]


def test_review_rate_and_agreement():
    report = score(PAIRS)
    assert report.review_rate == Ratio(2, 5)
    assert report.review_agreement == Ratio(4, 5)
    assert (report.unnecessary_reviews, report.missed_reviews) == (["b"], [])


def test_llm_cost_tokens_and_latency():
    report = score(PAIRS)
    assert report.llm_calls == 3
    assert report.outcomes == Counter({"ok": 2, "rate_limited": 1})
    assert (report.input_tokens, report.output_tokens) == (240, 20)
    assert report.cost_usd_micros == 35
    assert report.cost_per_message_micros == 35 / 8
    assert report.avg_ok_latency_ms == 900


def test_breakdown_by_parser():
    assert score(PAIRS).by_parser == {
        "icici": ParserRow(count=3, parse_ok=2, kind_ok=3, reviewed=2),
        "hdfc": ParserRow(count=2, parse_ok=2, kind_ok=2, reviewed=0),
    }


def test_ratio_shows_counts_with_the_percentage():
    assert str(Ratio(17, 18)) == "17/18 (94%)"
    assert str(Ratio(0, 0)) == "0/0 (n/a)"
