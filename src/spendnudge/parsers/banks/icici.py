import re

from spendnudge.domain.models import Direction, ParsedSms
from spendnudge.parsers.base import AMOUNT, amount_paise, upi_reference

NAME = "icici"

_UPI_DEBIT = re.compile(
    rf"ICICI Bank Acc(?:oun)?t \[ACCT\] debited for {AMOUNT} on [^;]+; (?P<payee>.+?) credited\.",
    re.IGNORECASE,
)


def parse(text: str) -> ParsedSms | None:
    match = _UPI_DEBIT.search(text)
    if not match or (amount := amount_paise(match)) is None:
        return None
    return ParsedSms(amount, Direction.DEBIT, match.group("payee").strip(), None, upi_reference(text), NAME)
