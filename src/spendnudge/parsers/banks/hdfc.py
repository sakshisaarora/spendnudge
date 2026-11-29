import re

from spendnudge.domain.models import Direction, ParsedSms
from spendnudge.parsers.base import AMOUNT, amount_paise, upi_reference

NAME = "hdfc"

# Matched by format, not bank name: several HDFC formats never say "HDFC".
_UPI_DEBIT = re.compile(
    rf"{AMOUNT} debited from A/c \[ACCT\] on \S+ to VPA (?P<vpa>[\w.\-]+@[\w.\-]+)", re.IGNORECASE
)
_CARD_SPEND = re.compile(
    rf"{AMOUNT} spent on (?:your )?(?:HDFC Bank )?(?:Credit|Debit) Card \[ACCT\] at (?P<merchant>.+?) on \d",
    re.IGNORECASE,
)
_SENT = re.compile(rf"Sent {AMOUNT} From HDFC Bank A/C \[ACCT\] To (?P<merchant>.+?) On \d", re.IGNORECASE)
_CREDIT = re.compile(
    rf"{AMOUNT} credited to (?:your )?A/c \[ACCT\] on \S+ (?:towards refund from|by \w+ from|from) "
    r"(?P<merchant>.+?)(?:\.\s|\.$|\s+UPI\b|$)",
    re.IGNORECASE,
)


def parse(text: str) -> ParsedSms | None:
    reference = upi_reference(text)
    if (match := _UPI_DEBIT.search(text)) and (amount := amount_paise(match)):
        vpa = match.group("vpa").rstrip(".")
        return ParsedSms(amount, Direction.DEBIT, vpa, vpa, reference, NAME)
    for pattern, direction in (
        (_CARD_SPEND, Direction.DEBIT),
        (_SENT, Direction.DEBIT),
        (_CREDIT, Direction.CREDIT),
    ):
        if (match := pattern.search(text)) and (amount := amount_paise(match)):
            return ParsedSms(amount, direction, match.group("merchant").strip(), None, reference, NAME)
    return None
