import sqlite3
from dataclasses import dataclass

from spendnudge.domain.models import LlmCall
from spendnudge.domain.totals import SpendRow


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


def get_message(conn: sqlite3.Connection, message_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()


def find_retryable_message_ids(
    conn: sqlite3.Connection, *, stuck_before: str, max_attempts: int
) -> list[int]:
    """Messages still 'received' since before the cutoff, or 'failed' with attempts left, oldest first."""
    rows = conn.execute(
        """
        SELECT id FROM messages
        WHERE (status = 'received' AND received_at < ?) OR (status = 'failed' AND attempts < ?)
        ORDER BY received_at, id
        """,
        (stuck_before, max_attempts),
    ).fetchall()
    return [row["id"] for row in rows]


def has_transaction(conn: sqlite3.Connection, message_id: int) -> bool:
    return (
        conn.execute("SELECT 1 FROM transactions WHERE message_id = ?", (message_id,)).fetchone() is not None
    )


def reference_exists(conn: sqlite3.Connection, reference_no: str) -> bool:
    return (
        conn.execute("SELECT 1 FROM transactions WHERE reference_no = ?", (reference_no,)).fetchone()
        is not None
    )


def find_alias(conn: sqlite3.Connection, merchant_norm: str) -> str | None:
    row = conn.execute(
        "SELECT category FROM merchant_aliases WHERE merchant_norm = ?", (merchant_norm,)
    ).fetchone()
    return row["category"] if row else None


def find_near_duplicate(
    conn: sqlite3.Connection,
    *,
    other_source: str,
    amount_paise: int,
    direction: str,
    start_utc: str,
    end_utc: str,
) -> int | None:
    """Earliest live transaction from the other source with the same amount and direction in [start, end)."""
    row = conn.execute(
        """
        SELECT t.id FROM transactions t JOIN messages m ON m.id = t.message_id
        WHERE m.source = ? AND t.amount_paise = ? AND t.direction = ? AND t.status <> 'rejected'
          AND t.occurred_at >= ? AND t.occurred_at < ?
        ORDER BY t.id LIMIT 1
        """,
        (other_source, amount_paise, direction, start_utc, end_utc),
    ).fetchone()
    return row["id"] if row else None


def insert_transaction(conn: sqlite3.Connection, values: dict[str, object]) -> int:
    columns = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)
    return conn.execute(
        f"INSERT INTO transactions ({columns}) VALUES ({placeholders}) RETURNING id", tuple(values.values())
    ).fetchone()["id"]


def insert_llm_call(conn: sqlite3.Connection, message_id: int, call: LlmCall, now: str) -> None:
    conn.execute(
        """
        INSERT INTO llm_calls (message_id, model, attempt, input_tokens, output_tokens, cost_usd_micros,
                               latency_ms, outcome, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            message_id,
            call.model,
            call.attempt,
            call.input_tokens,
            call.output_tokens,
            call.cost_usd_micros,
            call.latency_ms,
            call.outcome,
            now,
        ),
    )


def upsert_alias(conn: sqlite3.Connection, merchant_norm: str, category: str, source: str, now: str) -> None:
    """Insert or update an alias; a 'user' alias is never overwritten by 'llm'."""
    conn.execute(
        """
        INSERT INTO merchant_aliases (merchant_norm, category, source, updated_at) VALUES (?, ?, ?, ?)
        ON CONFLICT (merchant_norm) DO UPDATE
            SET category = excluded.category, source = excluded.source, updated_at = excluded.updated_at
            WHERE excluded.source = 'user' OR merchant_aliases.source = 'llm'
        """,
        (merchant_norm, category, source, now),
    )


def get_transaction(conn: sqlite3.Connection, transaction_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM transactions WHERE id = ?", (transaction_id,)).fetchone()


def oldest_review(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM transactions WHERE status = 'needs_review' ORDER BY occurred_at, id LIMIT 1"
    ).fetchone()


def apply_review_answer(
    conn: sqlite3.Connection,
    transaction_id: int,
    *,
    status: str,
    kind: str,
    category: str | None,
    keeps_duplicate_link: bool,
) -> bool:
    """Record the owner's answer; False if the row is no longer awaiting review (a repeated or stale tap)."""
    cursor = conn.execute(
        """
        UPDATE transactions
        SET status = ?, kind = ?, category = ?, parse_method = 'user', confidence = 'high',
            review_reason = CASE WHEN ? THEN review_reason END,
            duplicate_of = CASE WHEN ? THEN duplicate_of END
        WHERE id = ? AND status = 'needs_review'
        """,
        (status, kind, category, keeps_duplicate_link, keeps_duplicate_link, transaction_id),
    )
    return cursor.rowcount == 1


def spend_rows(conn: sqlite3.Connection, start_utc: str, end_utc: str) -> list[SpendRow]:
    """Every transaction in [start, end); which ones count is decided by `domain.totals`."""
    rows = conn.execute(
        "SELECT amount_paise, kind, category, status FROM transactions"
        " WHERE occurred_at >= ? AND occurred_at < ?",
        (start_utc, end_utc),
    ).fetchall()
    return [SpendRow(r["amount_paise"], r["kind"], r["category"], r["status"]) for r in rows]


def count_open_reviews(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM transactions WHERE status = 'needs_review'").fetchone()[0]


def get_settings(conn: sqlite3.Connection) -> sqlite3.Row:
    return conn.execute("SELECT monthly_budget_paise, roast_mode FROM settings WHERE id = 1").fetchone()


def set_monthly_budget(conn: sqlite3.Connection, budget_paise: int, now: str) -> None:
    conn.execute(
        "UPDATE settings SET monthly_budget_paise = ?, updated_at = ? WHERE id = 1", (budget_paise, now)
    )


def set_roast_mode(conn: sqlite3.Connection, enabled: bool, now: str) -> None:
    conn.execute("UPDATE settings SET roast_mode = ?, updated_at = ? WHERE id = 1", (int(enabled), now))


def created_budget_thresholds(conn: sqlite3.Connection, ist_month: str) -> frozenset[int]:
    """Thresholds already created this month, pending or sent; either way they are not created again."""
    rows = conn.execute(
        "SELECT alert_key FROM alerts WHERE alert_key LIKE ?", (f"budget_threshold:{ist_month}:%",)
    ).fetchall()
    return frozenset(int(row["alert_key"].rsplit(":", 1)[1]) for row in rows)


def insert_alert(
    conn: sqlite3.Connection, *, key: str, rule: str, transaction_id: int | None, body: str, now: str
) -> int | None:
    """Store a pending alert; None if its key already exists, which is how each alert fires once."""
    row = conn.execute(
        """
        INSERT INTO alerts (alert_key, rule, transaction_id, body, status, created_at)
        VALUES (?, ?, ?, ?, 'pending', ?)
        ON CONFLICT (alert_key) DO NOTHING
        RETURNING id
        """,
        (key, rule, transaction_id, body, now),
    ).fetchone()
    return row["id"] if row else None


def get_alert(conn: sqlite3.Connection, alert_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()


def mark_alert_sent(conn: sqlite3.Connection, alert_id: int, now: str) -> None:
    conn.execute(
        "UPDATE alerts SET status = 'sent', sent_at = ?, attempts = attempts + 1"
        " WHERE id = ? AND status = 'pending'",
        (now, alert_id),
    )


def record_alert_failure(conn: sqlite3.Connection, alert_id: int) -> None:
    conn.execute("UPDATE alerts SET attempts = attempts + 1 WHERE id = ? AND status = 'pending'", (alert_id,))


def resendable_alert_ids(
    conn: sqlite3.Connection, *, created_after: str, created_before: str, max_attempts: int
) -> list[int]:
    rows = conn.execute(
        """
        SELECT id FROM alerts
        WHERE status = 'pending' AND created_at > ? AND created_at <= ? AND attempts < ?
        ORDER BY created_at, id
        """,
        (created_after, created_before, max_attempts),
    ).fetchall()
    return [row["id"] for row in rows]


def set_message_status(conn: sqlite3.Connection, message_id: int, status: str) -> None:
    conn.execute("UPDATE messages SET status = ? WHERE id = ?", (status, message_id))


def mark_message_failed(conn: sqlite3.Connection, message_id: int, error: str) -> None:
    # Guarded so a slower duplicate worker cannot turn a processed message back into failed.
    with conn:
        conn.execute(
            """
            UPDATE messages SET status = 'failed', attempts = attempts + 1, last_error = ?
            WHERE id = ? AND status IN ('received', 'failed')
            """,
            (error[:200], message_id),
        )
