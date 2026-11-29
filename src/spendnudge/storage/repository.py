import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class StoredMessage:
    id: int
    is_new: bool


def insert_message(
    conn: sqlite3.Connection,
    *,
    source: str,
    redacted_text: str,
    dedupe_hmac: str,
    account_label: str | None,
    received_at: str,
    status: str,
    filter_reason: str | None,
) -> StoredMessage:
    """Insert a message, or return the existing one with the same dedupe HMAC."""
    with conn:
        row = conn.execute(
            """
            INSERT INTO messages (source, redacted_text, dedupe_hmac, account_label, received_at,
                                  status, filter_reason)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (dedupe_hmac) DO NOTHING
            RETURNING id
            """,
            (source, redacted_text, dedupe_hmac, account_label, received_at, status, filter_reason),
        ).fetchone()
    if row is not None:
        return StoredMessage(id=row["id"], is_new=True)
    existing = conn.execute("SELECT id FROM messages WHERE dedupe_hmac = ?", (dedupe_hmac,)).fetchone()
    return StoredMessage(id=existing["id"], is_new=False)
