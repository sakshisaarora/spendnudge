import re

from spendnudge.domain.models import Direction, ParsedSms
from spendnudge.parsers.base import AMOUNT, amount_paise, upi_reference

NAME = "generic"

_AMOUNT = re.compile(AMOUNT, re.IGNORECASE)
_DEBIT_WORD = re.compile(r"\b(?:debited|spent|sent|paid|withdrawn)\b", re.IGNORECASE)
_CREDIT_WORD = re.compile(r"\b(?:credited|received|refund(?:ed)?|reversed)\b", re.IGNORECASE)


def parse(text: str) -> ParsedSms | None:
    """Fallback for unknown formats: amount, direction and UPI reference; the row always goes to review.

    The reference lets a UPI-app SMS collapse into the bank SMS for the same payment.
    """
    match = _AMOUNT.search(text)
    if not match or (amount := amount_paise(match)) is None:
        return None
    debit, credit = _DEBIT_WORD.search(text), _CREDIT_WORD.search(text)
    if not debit and not credit:
        return None
    # The earliest verb describes the account owner's side ("debited ... X credited" is a debit).
    if debit and (not credit or debit.start() < credit.start()):
        direction = Direction.DEBIT
    else:
        direction = Direction.CREDIT
    return ParsedSms(amount, direction, None, None, upi_reference(text), NAME)
