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


def format_rupees(paise: int) -> str:
    """Display form with Indian digit grouping: 10234567 -> 'Rs 1,02,345.67'; whole rupees drop '.00'."""
    sign = "-" if paise < 0 else ""
    rupees, rest = divmod(abs(paise), 100)
    digits = str(rupees)
    head, tail = digits[:-3], digits[-3:]
    groups = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    grouped = ",".join([*groups, tail])
    return f"{sign}Rs {grouped}" + (f".{rest:02d}" if rest else "")
