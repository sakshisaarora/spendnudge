from datetime import UTC, datetime, timedelta, timezone

TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# India has no daylight saving, so a fixed offset is exact and needs no tz database (absent on Windows).
IST = timezone(timedelta(hours=5, minutes=30), "IST")


def ist_day_bounds(utc_timestamp: str) -> tuple[str, str]:
    """Half-open UTC range [start, end) of the IST calendar day containing the timestamp."""
    moment = datetime.strptime(utc_timestamp, TIMESTAMP_FORMAT).replace(tzinfo=UTC)
    start = moment.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    return _utc_range(start, end)


def ist_month_bounds(utc_timestamp: str) -> tuple[str, str]:
    """Half-open UTC range [start, end) of the IST calendar month containing the timestamp."""
    moment = datetime.strptime(utc_timestamp, TIMESTAMP_FORMAT).replace(tzinfo=UTC)
    start = moment.astimezone(IST).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start.month == 12:
        end = start.replace(year=start.year + 1, month=1)
    else:
        end = start.replace(month=start.month + 1)
    return _utc_range(start, end)


def ist_month(utc_timestamp: str) -> str:
    """'YYYY-MM' of the IST month, as used in budget alert keys."""
    moment = datetime.strptime(utc_timestamp, TIMESTAMP_FORMAT).replace(tzinfo=UTC)
    return moment.astimezone(IST).strftime("%Y-%m")


def _utc_range(start: datetime, end: datetime) -> tuple[str, str]:
    return start.astimezone(UTC).strftime(TIMESTAMP_FORMAT), end.astimezone(UTC).strftime(TIMESTAMP_FORMAT)
