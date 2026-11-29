import re

from spendnudge.domain.models import Direction, ParsedSms
from spendnudge.domain.money import to_paise

MAX_MERCHANT_CHARS = 64

_PREPOSITIONS = ("on", "at", "for", "to")
_CHAT = re.compile(
    r"(?:(?:spent|paid)\s+)?(?:(?:rs\.?|inr|₹)\s*)?(?P<amount>\d[\d,]*(?:\.\d+)?)\s+"
    rf"(?:(?:{'|'.join(_PREPOSITIONS)})\s+)?(?P<merchant>.+)",
    re.IGNORECASE,
)


def parse_chat(text: str) -> ParsedSms | None:
    """Manual spend entry: '[spent|paid] <amount> [on|at|for|to] <merchant>'. Spends only."""
    match = _CHAT.fullmatch(" ".join(text.split()))
    if not match:
        return None
    merchant = match.group("merchant")
    if (
        len(merchant) > MAX_MERCHANT_CHARS
        or merchant.lower() in _PREPOSITIONS
        or not any(ch.isalpha() for ch in merchant)
    ):
        return None
    try:
        paise = to_paise(match.group("amount"))
    except ValueError:
        return None
    return ParsedSms(
        amount_paise=paise,
        direction=Direction.DEBIT,
        merchant=merchant,
        vpa=None,
        reference_no=None,
        parser="chat",
    )
