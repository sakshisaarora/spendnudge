import logging
import sqlite3
from dataclasses import dataclass
from enum import StrEnum

from spendnudge.config import Settings
from spendnudge.domain.dedupe import message_hmac
from spendnudge.domain.filters import FilterReason, classify_sms
from spendnudge.domain.redaction import find_account_label, redact
from spendnudge.storage.repository import insert_message

logger = logging.getLogger(__name__)


class IngestStatus(StrEnum):
    RECEIVED = "received"
    FILTERED = "filtered"
    DUPLICATE = "duplicate"


@dataclass(frozen=True)
class IngestResult:
    status: IngestStatus
    message_id: int


def ingest_sms(conn: sqlite3.Connection, text: str, settings: Settings, received_at: str) -> IngestResult:
    """Fast, deterministic part of /sms: everything that needs the original text, then store redacted."""
    dedupe_hmac = message_hmac(text, settings.dedupe_hmac_key.get_secret_value())
    reason = classify_sms(text)
    account_label = find_account_label(text, settings.account_labels)
    redacted = redact(text, otp=reason is FilterReason.OTP)

    stored = insert_message(
        conn,
        source="sms",
        redacted_text=redacted,
        dedupe_hmac=dedupe_hmac,
        account_label=account_label,
        received_at=received_at,
        status="filtered" if reason else "received",
        filter_reason=reason.value if reason else None,
    )
    if not stored.is_new:
        status = IngestStatus.DUPLICATE
    elif reason:
        status = IngestStatus.FILTERED
    else:
        status = IngestStatus.RECEIVED
    fields = {"message_id": stored.id, "status": status.value}
    if reason:
        fields["filter_reason"] = reason.value
    logger.info("sms ingested", extra={"fields": fields})
    return IngestResult(status=status, message_id=stored.id)
