import re
from enum import StrEnum


class FilterReason(StrEnum):
    OTP = "otp"
    # Anything that is not a completed transaction: offers, balance notices, reminders.
    PROMO = "promo"


_OTP = re.compile(r"\b(?:otp|one[- ]time password|verification code)\b", re.IGNORECASE)
_AMOUNT = re.compile(r"\b(?:rs\.?|inr)\s*\d[\d,]*(?:\.\d+)?", re.IGNORECASE)
_PAST_TENSE_VERB = re.compile(
    r"\b(?:debited|credited|spent|sent|paid|received|refund(?:ed)?|reversed)\b", re.IGNORECASE
)
_ACCOUNT_OR_UPI = re.compile(r"(?:[Xx]{2,}|\*+)\d{3,6}\b|\bUPI\b|\bVPA\b", re.IGNORECASE)
# "Mandate" or "autopay" alone is not here: a completed autopay debit uses the same words.
_REMINDER = re.compile(r"\b(?:will be (?:debited|credited|charged)|is due|due (?:on|by))\b", re.IGNORECASE)


def classify_sms(text: str) -> FilterReason | None:
    """Return why the SMS should be filtered, or None if it looks like a completed transaction."""
    if _OTP.search(text):
        return FilterReason.OTP
    if _REMINDER.search(text):
        return FilterReason.PROMO
    if _AMOUNT.search(text) and _PAST_TENSE_VERB.search(text) and _ACCOUNT_OR_UPI.search(text):
        return None
    return FilterReason.PROMO
