import asyncio
from types import SimpleNamespace

import pytest

from spendnudge.bot.handlers import NOTHING_TO_REVIEW, review_answer_handler, review_command_handler
from spendnudge.domain.templates import ALREADY_ANSWERED, NOT_OFFERED
from spendnudge.pipeline import ingest_sms, no_llm, process_message
from spendnudge.storage.db import connect, init_db
from tests.conftest import load_sms
from tests.integration.test_chat_entries import SENT_AT, FakeMessage, send_chat
from tests.integration.test_confirmations import FakeNotifier

OWNER = 42


class FakeQuery:
    def __init__(self, data: str):
        self.data = data
        self.answers: list[str | None] = []
        self.edits: list[str] = []

    async def answer(self, text: str | None = None) -> None:
        self.answers.append(text)

    async def edit_message_text(self, text: str) -> None:
        self.edits.append(text)


@pytest.fixture
def owner_settings(settings):
    return settings.model_copy(update={"telegram_chat_id": OWNER})


@pytest.fixture
def db(owner_settings):
    conn = connect(owner_settings.db_path)
    init_db(conn)
    yield conn
    conn.close()


@pytest.fixture
def notifier():
    return FakeNotifier()


def receive(settings, notifier, text: str, received_at: str = "2026-11-28T10:00:00Z") -> int:
    conn = connect(settings.db_path)
    try:
        message_id = ingest_sms(conn, text, settings, received_at=received_at).message_id
    finally:
        conn.close()
    process_message(settings.db_path, message_id, settings, no_llm, notifier)
    return message_id


def txn_for(db, message_id: int):
    return db.execute("SELECT * FROM transactions WHERE message_id = ?", (message_id,)).fetchone()


def tap(settings, data: str, chat_id: int = OWNER, notifier=None) -> FakeQuery:
    query = FakeQuery(data)
    update = SimpleNamespace(callback_query=query, effective_chat=SimpleNamespace(id=chat_id))
    asyncio.run(review_answer_handler(settings, notifier or FakeNotifier())(update, None))
    return query


def button_data(notifier, label: str) -> str:
    [data] = [b.data for row in notifier.buttons[-1] for b in row if b.label == label]
    return data


def test_category_answer_confirms_and_remembers_the_merchant(owner_settings, db, notifier):
    message_id = receive(owner_settings, notifier, load_sms("icici_upi_debit"))
    query = tap(owner_settings, button_data(notifier, "Food delivery"))

    txn = txn_for(db, message_id)
    assert (txn["status"], txn["category"], txn["parse_method"], txn["confidence"]) == (
        "confirmed",
        "food_delivery",
        "user",
        "high",
    )
    assert (txn["review_reason"], txn["duplicate_of"]) == (None, None)
    alias = db.execute(
        "SELECT category, source FROM merchant_aliases WHERE merchant_norm = 'zomato'"
    ).fetchone()
    assert tuple(alias) == ("food_delivery", "user")
    assert query.edits == ["Rs 412 at ZOMATO: food delivery (saved)"]


def test_next_payment_to_an_answered_merchant_is_automatic(owner_settings, db, notifier):
    receive(owner_settings, notifier, load_sms("icici_upi_debit"))
    tap(owner_settings, button_data(notifier, "Food delivery"))
    second = load_sms("icici_upi_debit").replace("412.00", "389.00").replace("533412345678", "533499998888")
    message_id = receive(owner_settings, notifier, second)
    assert (txn_for(db, message_id)["status"], notifier.sent[-1]) == (
        "confirmed",
        "Rs 389 at ZOMATO: food delivery",
    )
    assert notifier.buttons[-1] == ()


def test_second_tap_changes_nothing(owner_settings, db, notifier):
    message_id = receive(owner_settings, notifier, load_sms("icici_upi_debit"))
    tap(owner_settings, button_data(notifier, "Food delivery"))
    query = tap(owner_settings, button_data(notifier, "Shopping"))
    assert txn_for(db, message_id)["category"] == "food_delivery"
    assert (query.answers, query.edits) == ([ALREADY_ANSWERED], [])


def test_person_to_person_can_be_marked_as_own_transfer(owner_settings, db, notifier):
    message_id = receive(owner_settings, notifier, load_sms("icici_p2p_debit"))
    query = tap(owner_settings, button_data(notifier, "My own transfer"))
    txn = txn_for(db, message_id)
    assert (txn["kind"], txn["category"], txn["status"]) == ("self_transfer", None, "confirmed")
    assert db.execute("SELECT COUNT(*) FROM merchant_aliases").fetchone()[0] == 0
    assert query.edits[0].endswith("your own transfer, not counted")


def test_same_payment_rejects_the_newer_row(owner_settings, db, notifier):
    sms_id = receive(owner_settings, notifier, load_sms("icici_upi_debit"))
    send_chat(owner_settings, notifier, "spent 412 on zomato", date=SENT_AT)
    assert notifier.sent[-1].startswith("Rs 412 at zomato may already be logged.")
    query = tap(owner_settings, button_data(notifier, "Same payment"))

    chat_txn = db.execute("SELECT * FROM transactions WHERE message_id != ?", (sms_id,)).fetchone()
    assert (chat_txn["status"], chat_txn["review_reason"]) == ("rejected", "possible_duplicate")
    assert chat_txn["duplicate_of"] == txn_for(db, sms_id)["id"]
    assert query.edits == ["Rs 412 at zomato: same payment, removed from totals"]


def test_category_on_a_possible_duplicate_keeps_both(owner_settings, db, notifier):
    sms_id = receive(owner_settings, notifier, load_sms("icici_upi_debit"))
    send_chat(owner_settings, notifier, "spent 412 on zomato", date=SENT_AT)
    tap(owner_settings, button_data(notifier, "Food delivery"))
    chat_txn = db.execute("SELECT * FROM transactions WHERE message_id != ?", (sms_id,)).fetchone()
    assert (chat_txn["status"], chat_txn["review_reason"], chat_txn["duplicate_of"]) == (
        "confirmed",
        None,
        None,
    )


def test_refund_review_asks_what_it_was_for_without_own_transfer(owner_settings, db, notifier):
    receive(owner_settings, notifier, load_sms("hdfc_refund"))
    assert notifier.sent == ["Refund Rs 299 from ZOMATO LTD, what was it for?"]
    labels = [b.label for row in notifier.buttons[-1] for b in row]
    assert "My own transfer" not in labels


@pytest.mark.parametrize(
    ("data", "answer"),
    [("r:999:food_delivery", ALREADY_ANSWERED), ("r:1:transfer", NOT_OFFERED), ("garbage", NOT_OFFERED)],
)
def test_forged_or_unknown_taps_change_nothing(owner_settings, db, notifier, data, answer):
    message_id = receive(owner_settings, notifier, load_sms("icici_upi_debit"))
    query = tap(owner_settings, data)
    assert txn_for(db, message_id)["status"] == "needs_review"
    assert (query.answers, query.edits) == ([answer], [])


def test_tap_from_another_chat_is_ignored(owner_settings, db, notifier):
    message_id = receive(owner_settings, notifier, load_sms("icici_upi_debit"))
    query = tap(owner_settings, button_data(notifier, "Food delivery"), chat_id=99)
    assert txn_for(db, message_id)["status"] == "needs_review"
    assert query.edits == []


def run_review_command(settings, notifier) -> FakeMessage:
    message = FakeMessage("/review", 1, SENT_AT)
    update = SimpleNamespace(effective_message=message, effective_chat=SimpleNamespace(id=OWNER))
    asyncio.run(review_command_handler(settings, notifier)(update, None))
    return message


def test_review_command_reasks_the_oldest_open_item(owner_settings, db, notifier):
    receive(owner_settings, notifier, load_sms("icici_p2p_debit"), received_at="2026-11-28T09:00:00Z")
    receive(owner_settings, notifier, load_sms("icici_upi_debit"), received_at="2026-11-28T10:00:00Z")
    first_prompt = notifier.sent[0]
    message = run_review_command(owner_settings, notifier)
    assert notifier.sent[-1] == first_prompt
    assert message.replies == []


def test_review_command_with_nothing_open(owner_settings, db, notifier):
    message = run_review_command(owner_settings, notifier)
    assert message.replies == [NOTHING_TO_REVIEW]
    assert notifier.sent == []
