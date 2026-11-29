import sqlite3
from datetime import UTC, datetime, timedelta, timezone

import pytest

from spendnudge.storage.db import connect, format_utc, init_db, utc_now

IST = timezone(timedelta(hours=5, minutes=30))


def test_format_utc_converts_ist_late_night_to_previous_utc_day():
    assert format_utc(datetime(2026, 11, 29, 0, 5, tzinfo=IST)) == "2026-11-28T18:35:00Z"


def test_format_utc_drops_microseconds():
    assert format_utc(datetime(2026, 11, 29, 10, 0, 0, 123456, tzinfo=UTC)) == "2026-11-29T10:00:00Z"


def test_format_utc_rejects_naive_datetime():
    with pytest.raises(ValueError):
        format_utc(datetime(2026, 11, 29, 10, 0))


def test_init_db_creates_six_tables_and_is_idempotent(tmp_path):
    conn = connect(tmp_path / "app.db")
    init_db(conn)
    init_db(conn)
    tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert tables == {"messages", "transactions", "merchant_aliases", "alerts", "llm_calls", "settings"}
    assert conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 1


def test_connect_sets_wal_and_foreign_keys(tmp_path):
    conn = connect(tmp_path / "app.db")
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_schema_accepts_helper_timestamps_and_rejects_isoformat(tmp_path):
    conn = connect(tmp_path / "app.db")
    init_db(conn)
    insert = (
        "INSERT INTO messages (source, redacted_text, dedupe_hmac, received_at, status) "
        "VALUES ('sms', 'x', ?, ?, 'received')"
    )
    conn.execute(insert, ("a" * 64, utc_now()))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, ("b" * 64, datetime.now(UTC).isoformat()))
