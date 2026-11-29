from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from spendnudge.domain.models import CategoryResult, ReviewReason
from spendnudge.jobs.retry_sweep import MAX_ATTEMPTS, sweep_messages
from spendnudge.main import create_app
from spendnudge.notify.base import LogNotifier
from spendnudge.pipeline import ingest_sms, no_llm
from spendnudge.storage.db import connect, init_db
from tests.conftest import load_sms

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
OLD = "2026-11-29T11:50:00Z"
FRESH = "2026-11-29T11:58:00Z"


def failing(merchant: str) -> CategoryResult:
    raise RuntimeError("down")


@pytest.fixture
def db(settings):
    conn = connect(settings.db_path)
    init_db(conn)
    yield conn
    conn.close()


def stored(db, settings, name: str, received_at: str) -> int:
    return ingest_sms(db, load_sms(name), settings, received_at=received_at).message_id


def status(db, message_id: int) -> tuple[str, int]:
    row = db.execute("SELECT status, attempts FROM messages WHERE id = ?", (message_id,)).fetchone()
    return row["status"], row["attempts"]


def test_stuck_received_message_is_processed(db, settings):
    message_id = stored(db, settings, "icici_upi_debit", OLD)
    assert sweep_messages(settings, no_llm, LogNotifier(), now=NOW) == 1
    assert status(db, message_id) == ("processed", 0)
    assert db.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1


def test_recently_received_message_is_left_to_its_background_task(db, settings):
    message_id = stored(db, settings, "icici_upi_debit", FRESH)
    assert sweep_messages(settings, no_llm, LogNotifier(), now=NOW) == 0
    assert status(db, message_id) == ("received", 0)


def test_failed_message_is_retried_without_waiting(db, settings):
    message_id = stored(db, settings, "hdfc_card_spend", FRESH)
    db.execute("UPDATE messages SET status = 'failed', attempts = 2 WHERE id = ?", (message_id,))
    db.commit()
    assert sweep_messages(settings, no_llm, LogNotifier(), now=NOW) == 1
    assert status(db, message_id) == ("processed", 2)


def test_failures_count_attempts_and_stop_at_the_limit(db, settings):
    message_id = stored(db, settings, "hdfc_card_spend", OLD)
    for _ in range(MAX_ATTEMPTS + 2):
        sweep_messages(settings, failing, LogNotifier(), now=NOW)
    assert status(db, message_id) == ("failed", MAX_ATTEMPTS)
    assert sweep_messages(settings, failing, LogNotifier(), now=NOW) == 0


def test_filtered_and_processed_messages_are_ignored(db, settings):
    stored(db, settings, "otp_transaction", OLD)
    processed = stored(db, settings, "icici_upi_debit", OLD)
    sweep_messages(settings, no_llm, LogNotifier(), now=NOW)
    assert sweep_messages(settings, no_llm, LogNotifier(), now=NOW) == 0
    assert status(db, processed) == ("processed", 0)


def test_llm_unavailable_is_not_a_failure(db, settings):
    message_id = stored(db, settings, "hdfc_card_spend", OLD)
    sweep_messages(
        settings, lambda m: CategoryResult(None, ReviewReason.LLM_UNAVAILABLE), LogNotifier(), now=NOW
    )
    assert status(db, message_id) == ("processed", 0)


def test_lifespan_starts_and_stops_the_sweep(settings):
    app = create_app(settings)
    with TestClient(app):
        scheduler = app.state.scheduler
        assert scheduler.running
        assert scheduler.get_job("retry_sweep") is not None
    assert not scheduler.running
