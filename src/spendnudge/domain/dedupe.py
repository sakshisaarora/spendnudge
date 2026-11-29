import hashlib
import hmac


def message_hmac(text: str, key: str) -> str:
    """HMAC-SHA256 of the original SMS text with whitespace normalized.

    Computed before redaction so two payments that differ only in a redacted field stay distinct;
    keyed so a stored value cannot be confirmed by hashing a guessed SMS.
    """
    normalized = " ".join(text.split())
    return hmac.new(key.encode("utf-8"), normalized.encode("utf-8"), hashlib.sha256).hexdigest()
