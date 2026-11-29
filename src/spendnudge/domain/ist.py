from datetime import UTC, datetime, timedelta, timezone

TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# India has no daylight saving, so a fixed offset is exact and needs no tz database (absent on Windows).
IST = timezone(timedelta(hours=5, minutes=30), "IST")


def ist_day_bounds(utc_timestamp: str) -> tuple[str, str]:
    """Half-open UTC range [start, end) of the IST calendar day containing the timestamp."""
    moment = datetime.strptime(utc_timestamp, TIMESTAMP_FORMAT).replace(tzinfo=UTC)
    start = moment.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    return start.astimezone(UTC).strftime(TIMESTAMP_FORMAT), end.astimezone(UTC).strftime(TIMESTAMP_FORMAT)
