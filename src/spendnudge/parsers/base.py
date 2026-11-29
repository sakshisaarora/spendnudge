import re
from collections.abc import Callable

from spendnudge.domain.models import ParsedSms
from spendnudge.domain.money import to_paise

# A parser takes whitespace-normalized, redacted SMS text and returns None if the format is not its own.
Parser = Callable[[str], ParsedSms | None]

AMOUNT = r"(?:Rs\.?|INR)\s*(?P<amount>\d[\d,]*(?:\.\d{1,2})?)"

# Only the 12-digit UPI reference is kept; it is shared by the bank SMS and the UPI-app SMS for one payment.
_UPI_REFERENCE = re.compile(r"\b(?:UPI|Ref)(?:\s*Ref)?(?:\s*No\.?)?[\s:.]*(\d{12})\b", re.IGNORECASE)


def amount_paise(match: re.Match[str]) -> int | None:
    try:
        return to_paise(match.group("amount"))
    except ValueError:
        return None


def upi_reference(text: str) -> str | None:
    match = _UPI_REFERENCE.search(text)
    return match.group(1) if match else None
