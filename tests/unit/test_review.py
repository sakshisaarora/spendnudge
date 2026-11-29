import pytest

from spendnudge.domain.models import Category, Kind, ReviewReason
from spendnudge.domain.review import SAME_PAYMENT, SELF_TRANSFER, Resolution, resolve, review_choices

CATEGORIES = tuple(c.value for c in Category)


@pytest.mark.parametrize(
    "reason",
    [
        ReviewReason.GENERIC_PARSER,
        ReviewReason.MISSING_MERCHANT,
        ReviewReason.LLM_OTHER,
        ReviewReason.LLM_UNAVAILABLE,
        ReviewReason.LLM_INVALID,
    ],
)
def test_plain_review_offers_only_categories(reason):
    assert review_choices(reason, Kind.SPEND) == CATEGORIES


def test_person_to_person_also_offers_own_transfer():
    assert review_choices(ReviewReason.PERSON_TO_PERSON, Kind.SPEND) == (*CATEGORIES, SELF_TRANSFER)


def test_possible_duplicate_also_offers_same_payment():
    assert review_choices(ReviewReason.POSSIBLE_DUPLICATE, Kind.SPEND) == (*CATEGORIES, SAME_PAYMENT)


def test_refund_never_offers_own_transfer():
    assert SELF_TRANSFER not in review_choices(ReviewReason.PERSON_TO_PERSON, Kind.REFUND)


def test_category_answer_confirms_and_is_remembered():
    assert resolve(ReviewReason.LLM_UNAVAILABLE, Kind.SPEND, "eating_out") == Resolution(
        status="confirmed",
        kind=Kind.SPEND,
        category=Category.EATING_OUT,
        keeps_duplicate_link=False,
        remember_alias=True,
    )


def test_category_answer_on_a_possible_duplicate_means_two_payments():
    resolution = resolve(ReviewReason.POSSIBLE_DUPLICATE, Kind.SPEND, "food_delivery")
    assert (resolution.status, resolution.category, resolution.keeps_duplicate_link) == (
        "confirmed",
        Category.FOOD_DELIVERY,
        False,
    )


def test_own_transfer_answer_changes_kind_and_is_not_remembered():
    assert resolve(ReviewReason.PERSON_TO_PERSON, Kind.SPEND, SELF_TRANSFER) == Resolution(
        status="confirmed",
        kind=Kind.SELF_TRANSFER,
        category=None,
        keeps_duplicate_link=False,
        remember_alias=False,
    )


def test_same_payment_rejects_and_keeps_the_link():
    assert resolve(ReviewReason.POSSIBLE_DUPLICATE, Kind.SPEND, SAME_PAYMENT) == Resolution(
        status="rejected",
        kind=Kind.SPEND,
        category=None,
        keeps_duplicate_link=True,
        remember_alias=False,
    )


@pytest.mark.parametrize(
    ("reason", "kind", "choice"),
    [
        (ReviewReason.LLM_UNAVAILABLE, Kind.SPEND, SELF_TRANSFER),
        (ReviewReason.LLM_UNAVAILABLE, Kind.SPEND, SAME_PAYMENT),
        (ReviewReason.PERSON_TO_PERSON, Kind.REFUND, SELF_TRANSFER),
        (ReviewReason.LLM_UNAVAILABLE, Kind.SPEND, "transfer"),
        (ReviewReason.LLM_UNAVAILABLE, Kind.SPEND, ""),
    ],
)
def test_choices_not_offered_are_refused(reason, kind, choice):
    assert resolve(reason, kind, choice) is None
