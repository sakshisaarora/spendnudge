import logging
from datetime import UTC, datetime

from spendnudge.config import Settings
from spendnudge.domain.ist import IST, TIMESTAMP_FORMAT, ist_day_bounds, ist_month_bounds
from spendnudge.domain.templates import daily_report_text
from spendnudge.domain.totals import summarize
from spendnudge.notify.base import Notifier
from spendnudge.pipeline import deliver_alerts
from spendnudge.storage import repository as repo
from spendnudge.storage.db import connect, format_utc

logger = logging.getLogger(__name__)

# If the laptop was asleep at report time, still send it when it wakes within this window.
MISFIRE_GRACE_SECONDS = 3600


def report_time_utc(ist_hour: int) -> tuple[int, int]:
    """IST has no daylight saving, so the report hour maps to one fixed UTC hour and minute."""
    minutes = (ist_hour * 60 - 330) % (24 * 60)
    return divmod(minutes, 60)


def send_daily_report(settings: Settings, notifier: Notifier, now: datetime | None = None) -> bool:
    """Build today's report and send it once; the outbox key makes a second run the same day a no-op."""
    now_utc = format_utc(now or datetime.now(UTC))
    day_start, day_end = ist_day_bounds(now_utc)
    month_start, month_end = ist_month_bounds(now_utc)
    conn = connect(settings.db_path)
    try:
        preferences = repo.get_settings(conn)
        body = daily_report_text(
            now_utc,
            summarize(repo.spend_rows(conn, day_start, day_end)),
            summarize(repo.spend_rows(conn, month_start, month_end)),
            budget_paise=preferences["monthly_budget_paise"],
            open_reviews=repo.count_open_reviews(conn),
            roast=bool(preferences["roast_mode"]),
        )
        day = datetime.strptime(day_start, TIMESTAMP_FORMAT).replace(tzinfo=UTC).astimezone(IST)
        with conn:
            alert_id = repo.insert_alert(
                conn,
                key=f"daily_report:{day:%Y-%m-%d}",
                rule="daily_report",
                transaction_id=None,
                body=body,
                now=now_utc,
            )
        if alert_id is None:
            logger.info("daily report already created")
            return False
        return deliver_alerts(conn, notifier, [alert_id]) == 1
    finally:
        conn.close()
