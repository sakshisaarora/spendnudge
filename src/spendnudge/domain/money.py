import re
from decimal import Decimal

_AMOUNT = re.compile(r"\d+(?:\.\d{1,2})?")


def to_paise(text: str) -> int:
    """Convert a rupee amount as printed in an SMS ('1,02,345.67', '59') to positive integer paise."""
    digits = text.replace(",", "")
    if not _AMOUNT.fullmatch(digits):
        raise ValueError(f"not a rupee amount: {text!r}")
    paise = int(Decimal(digits) * 100)
    if paise == 0:
        raise ValueError("amount is zero")
    return paise
