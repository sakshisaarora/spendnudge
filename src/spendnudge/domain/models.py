from dataclasses import dataclass
from enum import StrEnum


class Direction(StrEnum):
    DEBIT = "debit"
    CREDIT = "credit"


class Kind(StrEnum):
    SPEND = "spend"
    REFUND = "refund"
    SELF_TRANSFER = "self_transfer"
    CARD_BILL_PAYMENT = "card_bill_payment"
    INCOME = "income"


COUNTED_KINDS = frozenset({Kind.SPEND, Kind.REFUND})


class ReviewReason(StrEnum):
    GENERIC_PARSER = "generic_parser"
    MISSING_MERCHANT = "missing_merchant"
    PERSON_TO_PERSON = "person_to_person"
    LLM_OTHER = "llm_other"
    LLM_UNAVAILABLE = "llm_unavailable"
    LLM_INVALID = "llm_invalid"
    POSSIBLE_DUPLICATE = "possible_duplicate"


class Category(StrEnum):
    FOOD_DELIVERY = "food_delivery"
    EATING_OUT = "eating_out"
    GROCERIES = "groceries"
    SHOPPING = "shopping"
    TRANSPORT = "transport"
    BILLS = "bills"
    ENTERTAINMENT = "entertainment"
    OTHER = "other"


@dataclass(frozen=True)
class LlmCall:
    """One HTTP attempt to the LLM; tokens and cost are None when the attempt got no usable reply."""

    model: str
    attempt: int
    input_tokens: int | None
    output_tokens: int | None
    cost_usd_micros: int | None
    latency_ms: int
    outcome: str


@dataclass(frozen=True)
class CategoryResult:
    """What a categorizer returns: a category, or why it could not give one, plus the attempts it made."""

    category: Category | None
    failure: ReviewReason | None
    calls: tuple[LlmCall, ...] = ()


@dataclass(frozen=True)
class ParsedSms:
    amount_paise: int
    direction: Direction
    merchant: str | None
    vpa: str | None
    reference_no: str | None
    parser: str
