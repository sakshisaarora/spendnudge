import re

_ACCOUNT_MASK = re.compile(r"(?<![\w*])(?:[Xx]{2,}|\*+)(\d{3,6})\b")
_BALANCE = re.compile(
    r"\b(?:(?:avl|avbl|available|clr|clear|closing)\.?\s*)?(?:bal(?:ance)?|lmt|limit)\b\.?"
    r"\s*(?:is\b|:|-)?\s*(?:rs\.?|inr)?\s*\d[\d,]*(?:\.\d+)?(?:\s*(?:cr|dr))?\b",
    re.IGNORECASE,
)
# Standalone 4-8 digit runs; the lookarounds skip amounts like 2500.00 and long phone numbers.
_OTP_CODE = re.compile(r"(?<![\d.,])\d{4,8}(?!\d|[.,]\d)")


def redact(text: str, *, otp: bool = False) -> str:
    """Mask account numbers and balances; mask OTP codes too when the message is an OTP.

    Only account-shaped patterns are touched, so amounts, UPI references and chat numbers survive.
    """
    redacted = _ACCOUNT_MASK.sub("[ACCT]", text)
    redacted = _BALANCE.sub("[BAL]", redacted)
    if otp:
        redacted = _OTP_CODE.sub("[CODE]", redacted)
    return redacted


def find_account_label(text: str, labels: dict[str, str]) -> str | None:
    """Label of the first masked account in the text that matches a configured last-digits key."""
    for match in _ACCOUNT_MASK.finditer(text):
        digits = match.group(1)
        for key, label in labels.items():
            # Banks show 3 or 4 trailing digits, so either side may be the longer one.
            if digits.endswith(key) or key.endswith(digits):
                return label
    return None
