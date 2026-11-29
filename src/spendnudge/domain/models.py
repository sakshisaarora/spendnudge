from dataclasses import dataclass
from enum import StrEnum


class Direction(StrEnum):
    DEBIT = "debit"
    CREDIT = "credit"


@dataclass(frozen=True)
class ParsedSms:
    amount_paise: int
    direction: Direction
    merchant: str | None
    vpa: str | None
    reference_no: str | None
    parser: str
