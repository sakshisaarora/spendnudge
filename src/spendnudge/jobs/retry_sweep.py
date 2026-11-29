import logging
from datetime import UTC, datetime, timedelta

from spendnudge.config import Settings
from spendnudge.notify.base import Notifier
from spendnudge.pipeline import Categorizer, process_message
from spendnudge.storage.db import connect, format_utc
from spendnudge.storage.repository import find_retryable_message_ids

logger = logging.getLogger(__name__)

# Longer than the worst-case LLM retry time, so the sweep does not race the original background task.
STUCK_AFTER = timedelta(minutes=5)
MAX_ATTEMPTS = 5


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
