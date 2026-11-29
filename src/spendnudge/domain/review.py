from dataclasses import dataclass

from spendnudge.domain.models import Category, Kind, ReviewReason

SELF_TRANSFER = "self"
SAME_PAYMENT = "same"

_CATEGORIES = tuple(c.value for c in Category)


@dataclass(frozen=True)
class Resolution:
    status: str
    kind: Kind
    category: Category | None
    keeps_duplicate_link: bool
    remember_alias: bool


def review_choices(reason: ReviewReason, kind: Kind) -> tuple[str, ...]:
    """One tap answers any review: a category always works; extras depend on why it was asked."""
    if reason is ReviewReason.PERSON_TO_PERSON and kind is Kind.SPEND:
        return (*_CATEGORIES, SELF_TRANSFER)
    # A category tap on a possible duplicate means "two payments, and this is what the second was".
    if reason is ReviewReason.POSSIBLE_DUPLICATE:
        return (*_CATEGORIES, SAME_PAYMENT)
    return _CATEGORIES


def resolve(reason: ReviewReason, kind: Kind, choice: str) -> Resolution | None:
    """What an answer does to the transaction; None for a choice that was never offered."""
    if choice not in review_choices(reason, kind):
        return None
    if choice == SELF_TRANSFER:
        return Resolution("confirmed", Kind.SELF_TRANSFER, None, False, False)
    if choice == SAME_PAYMENT:
        return Resolution("rejected", kind, None, True, False)
    return Resolution("confirmed", kind, Category(choice), False, True)
