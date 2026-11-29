import re
from collections.abc import Iterable

from spendnudge.domain.models import COUNTED_KINDS, Direction, Kind, ParsedSms, ReviewReason

_CARD_BILL = re.compile(
    r"\bcredit card\b|\bcard bill\b|\bcc (?:bill|payment)\b|\breceived on your\b.*\bcard\b", re.IGNORECASE
)
_REFUND = re.compile(r"\brefund(?:ed)?\b|\brevers(?:al|ed)\b", re.IGNORECASE)
_GATEWAY_MARKERS = ("payu", "razorpay", "rzp", "paytm", "cashfree", "billdesk", "pay")
_BUSINESS_WORDS = frozenset(
    {
        "ltd",
        "pvt",
        "private",
        "limited",
        "llp",
        "pay",
        "store",
        "stores",
        "mart",
        "foods",
        "services",
        "commerce",
        "technologies",
        "tech",
        "india",
        "enterprises",
        "restaurant",
        "cafe",
        "bank",
    }
)
_LEGAL_SUFFIXES = frozenset({"ltd", "pvt", "private", "limited", "llp", "inc", "india", "commerce"})
# A bank may truncate the payee name; a shorter overlap would match unrelated people.
_MIN_NAME_OVERLAP = 6


def normalize_merchant(merchant: str) -> str:
    """Alias-table key: lowercase words, VPA domain and gateway handles dropped, legal suffixes dropped."""
    local = merchant.split("@", 1)[0] if "@" in merchant else merchant
    words = [w for w in re.split(r"[^a-z0-9]+", local.lower()) if w]
    if "@" in merchant:
        words = [w for w in words if w not in _GATEWAY_MARKERS]
    while len(words) > 1 and words[-1] in _LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words)


def _is_own(parsed: ParsedSms, own_names: Iterable[str], own_vpas: Iterable[str]) -> bool:
    if parsed.vpa and parsed.vpa.lower() in {v.lower() for v in own_vpas}:
        return True
    if not parsed.merchant:
        return False
    payee = " ".join(parsed.merchant.lower().split())
    for name in own_names:
        own = " ".join(name.lower().split())
        shorter, longer = sorted((payee, own), key=len)
        if len(shorter) >= _MIN_NAME_OVERLAP and longer.startswith(shorter):
            return True
    return False


def classify_kind(
    parsed: ParsedSms, redacted_text: str, *, own_names: Iterable[str], own_vpas: Iterable[str]
) -> Kind:
    if _CARD_BILL.search(parsed.merchant or "") or (
        parsed.direction is Direction.CREDIT and _CARD_BILL.search(redacted_text)
    ):
        return Kind.CARD_BILL_PAYMENT
    if _is_own(parsed, own_names, own_vpas):
        return Kind.SELF_TRANSFER
    if parsed.direction is Direction.CREDIT:
        return Kind.REFUND if _REFUND.search(redacted_text) else Kind.INCOME
    return Kind.SPEND


def is_person_to_person(parsed: ParsedSms, kind: Kind) -> bool:
    if kind is not Kind.SPEND or not parsed.merchant:
        return False
    if parsed.vpa:
        handle = parsed.vpa.split("@", 1)[0].lower()
        tokens = set(re.split(r"[^a-z0-9]+", handle))
        # Short "pay" must be a whole token, or names like "upayan" would look like merchants.
        return not (
            tokens & set(_GATEWAY_MARKERS) or any(m in handle for m in _GATEWAY_MARKERS if len(m) > 3)
        )
    words = parsed.merchant.lower().split()
    return 2 <= len(words) <= 4 and all(w.isalpha() for w in words) and not _BUSINESS_WORDS & set(words)


def structural_review_reason(parsed: ParsedSms, kind: Kind, person_to_person: bool) -> ReviewReason | None:
    """Review triggers known from the SMS alone; only kinds that count toward spend are ever asked about."""
    if kind not in COUNTED_KINDS:
        return None
    if parsed.parser == "generic":
        return ReviewReason.GENERIC_PARSER
    if not parsed.merchant:
        return ReviewReason.MISSING_MERCHANT
    if person_to_person:
        return ReviewReason.PERSON_TO_PERSON
    return None
