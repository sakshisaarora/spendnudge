import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from spendnudge.bot.handlers import CHAT_HINT, chat_entry_handler
from spendnudge.pipeline import ingest_sms, no_llm, process_message
from spendnudge.storage.db import connect, init_db
from tests.conftest import load_sms
from tests.integration.test_confirmations import FakeNotifier

CHAT_ID = 42
SENT_AT = datetime(2026, 11, 28, 10, 30, 5, tzinfo=UTC)


class FakeMessage:
    def __init__(self, text: str, message_id: int, date: datetime):
        self.text = text
        self.message_id = message_id
        self.date = date
        self.replies: list[str] = []

    async def reply_text(self, text: str) -> None:
        self.replies.append(text)


@pytest.fixture
def db(settings):
    conn = connect(settings.db_path)
    init_db(conn)
    yield conn
    conn.close()


@pytest.fixture
def notifier():
    return FakeNotifier()


def send_chat(settings, notifier, text: str, message_id: int = 1, date: datetime = SENT_AT) -> FakeMessage:
    message = FakeMessage(text, message_id, date)
    update = SimpleNamespace(effective_message=message, effective_chat=SimpleNamespace(id=CHAT_ID))
    asyncio.run(chat_entry_handler(settings, no_llm, notifier)(update, None))
    return message


def chat_transactions(db):
    return db.execute(
        "SELECT t.*, m.redacted_text FROM transactions t JOIN messages m ON m.id = t.message_id"
        " WHERE m.source = 'chat'"
    ).fetchall()


def test_chat_entry_becomes_a_transaction_and_is_confirmed(settings, db, notifier):
    message = send_chat(settings, notifier, "spent 250 on chai")
    [txn] = chat_transactions(db)
    assert (txn["kind"], txn["amount_paise"], txn["direction"], txn["parser"]) == (
        "spend",
        25000,
        "debit",
        "chat",
    )
    assert (txn["merchant_raw"], txn["merchant_norm"]) == ("chai", "chai")
    assert txn["occurred_at"] == "2026-11-28T10:30:05Z"
    assert (txn["status"], txn["review_reason"]) == ("needs_review", "llm_unavailable")
    assert notifier.sent == ["Rs 250 to chai, what was this?"]
    assert message.replies == []


def test_known_alias_is_confirmed(settings, db, notifier):
    db.execute("INSERT INTO merchant_aliases VALUES ('chai', 'eating_out', 'user', '2026-11-29T10:00:00Z')")
    db.commit()
    send_chat(settings, notifier, "120 chai")
    [txn] = chat_transactions(db)
    assert (txn["status"], txn["category"], txn["confidence"]) == ("confirmed", "eating_out", "high")
    assert notifier.sent == ["Rs 120 at chai: eating out"]


def test_unparseable_text_gets_a_hint_and_is_not_stored(settings, db, notifier):
    message = send_chat(settings, notifier, "how much did I spend?")
    assert message.replies == [CHAT_HINT]
    assert db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
    assert notifier.sent == []


def test_telegram_redelivery_is_stored_once(settings, db, notifier):
    send_chat(settings, notifier, "spent 250 on chai", message_id=7)
    send_chat(settings, notifier, "spent 250 on chai", message_id=7)
    assert len(chat_transactions(db)) == 1
    assert len(notifier.sent) == 1


def test_same_text_in_two_messages_is_two_spends(settings, db, notifier):
    send_chat(settings, notifier, "spent 20 on chai", message_id=1)
    send_chat(settings, notifier, "spent 20 on chai", message_id=2)
    assert len(chat_transactions(db)) == 2


def test_chat_entry_for_a_payment_already_seen_by_sms_is_flagged(settings, db, notifier):
    sms = ingest_sms(db, load_sms("icici_upi_debit"), settings, received_at="2026-11-28T15:00:00Z")
    process_message(settings.db_path, sms.message_id, settings, no_llm, notifier)
    send_chat(settings, notifier, "spent 412 on zomato")
    [txn] = chat_transactions(db)
    sms_txn = db.execute("SELECT id FROM transactions WHERE message_id = ?", (sms.message_id,)).fetchone()
    assert (txn["review_reason"], txn["duplicate_of"]) == ("possible_duplicate", sms_txn["id"])


def test_chat_entry_after_ist_midnight_is_not_matched_to_the_previous_day(settings, db, notifier):
    sms = ingest_sms(db, load_sms("icici_upi_debit"), settings, received_at="2026-11-28T18:29:00Z")
    process_message(settings.db_path, sms.message_id, settings, no_llm, notifier)
    send_chat(settings, notifier, "spent 412 on zomato", date=datetime(2026, 11, 28, 18, 31, tzinfo=UTC))
    [txn] = chat_transactions(db)
    assert (txn["review_reason"], txn["duplicate_of"]) == ("llm_unavailable", None)


def test_payment_to_own_name_is_a_self_transfer_and_silent(settings, db, notifier):
    send_chat(settings, notifier, "paid 2000 to Priya Sharma")
    [txn] = chat_transactions(db)
    assert txn["kind"] == "self_transfer"
    assert notifier.sent == []


def test_payment_to_a_person_goes_to_review(settings, db, notifier):
    send_chat(settings, notifier, "paid 300 to Ramesh Kumar")
    [txn] = chat_transactions(db)
    assert txn["review_reason"] == "person_to_person"


def test_account_numbers_typed_in_chat_are_redacted(settings, db, notifier):
    send_chat(settings, notifier, "spent 500 on rent from XX1234")
    [txn] = chat_transactions(db)
    assert "1234" not in txn["redacted_text"]
