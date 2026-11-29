import logging
from datetime import UTC, datetime, timedelta

from spendnudge.config import Settings
from spendnudge.notify.base import Notifier
from spendnudge.pipeline import Categorizer, deliver_alerts, process_message
from spendnudge.storage.db import connect, format_utc
from spendnudge.storage.repository import find_retryable_message_ids, resendable_alert_ids

logger = logging.getLogger(__name__)

# Longer than the worst-case LLM retry time, so the sweep does not race the original background task.
STUCK_AFTER = timedelta(minutes=5)
MAX_ATTEMPTS = 5

# The first send happens right after the alert is created; waiting avoids sending it twice.
RESEND_AFTER = timedelta(minutes=2)
# Same limit as real-time alerts: a nudge that could not go out within the hour is dropped, not sent late.
RESEND_WINDOW = timedelta(minutes=60)
MAX_ALERT_ATTEMPTS = 5


def sweep_messages(
    settings: Settings, categorizer: Categorizer, notifier: Notifier, now: datetime | None = None
) -> int:
    """Reprocess stuck or failed messages; returns how many were attempted."""
    now = now or datetime.now(UTC)
    conn = connect(settings.db_path)
    try:
        ids = find_retryable_message_ids(
            conn, stuck_before=format_utc(now - STUCK_AFTER), max_attempts=MAX_ATTEMPTS
        )
    finally:
        conn.close()
    for message_id in ids:
        process_message(settings.db_path, message_id, settings, categorizer, notifier)
    if ids:
        logger.info("retry sweep", extra={"fields": {"attempted": len(ids)}})
    return len(ids)


def resend_alerts(settings: Settings, notifier: Notifier, now: datetime | None = None) -> int:
    """Resend alerts still pending after a failed send (e.g. Telegram down); returns how many went out."""
    now = now or datetime.now(UTC)
    conn = connect(settings.db_path)
    try:
        ids = resendable_alert_ids(
            conn,
            created_after=format_utc(now - RESEND_WINDOW),
            created_before=format_utc(now - RESEND_AFTER),
            max_attempts=MAX_ALERT_ATTEMPTS,
        )
        delivered = deliver_alerts(conn, notifier, ids)
    finally:
        conn.close()
    if ids:
        logger.info("alert resend", extra={"fields": {"attempted": len(ids), "delivered": delivered}})
    return delivered
