import sqlite3
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

from spendnudge.domain.ist import TIMESTAMP_FORMAT


def format_utc(moment: datetime) -> str:
    """Render an aware datetime in the one format the schema accepts."""
    if moment.tzinfo is None:
        raise ValueError("naive datetime: timezone is required")
    return moment.astimezone(UTC).strftime(TIMESTAMP_FORMAT)


def utc_now() -> str:
    return format_utc(datetime.now(UTC))


def connect(db_path: Path | str) -> sqlite3.Connection:
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'messages'").fetchone()
    if exists:
        return
    schema = files("spendnudge.storage").joinpath("schema.sql").read_text(encoding="utf-8")
    conn.executescript(schema)
