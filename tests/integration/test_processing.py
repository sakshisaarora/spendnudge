import pytest
from fastapi.testclient import TestClient

from spendnudge.domain.models import Category, CategoryResult, ReviewReason
from spendnudge.main import create_app
from spendnudge.notify.base import LogNotifier
from spendnudge.pipeline import process_message
from spendnudge.storage.db import connect
from tests.conftest import load_sms


class FakeCategorizer:
    def __init__(self, result: CategoryResult | Exception):
        self.result = result
        self.calls: list[str] = []

    def __call__(self, merchant: str) -> CategoryResult:
        self.calls.append(merchant)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


UNAVAILABLE = CategoryResult(None, ReviewReason.LLM_UNAVAILABLE)


@pytest.fixture
def categorizer():
    return FakeCategorizer(UNAVAILABLE)


@pytest.fixture
def client(settings, categorizer):
    with TestClient(create_app(settings, categorizer=categorizer)) as test_client:
        test_client.headers["X-Webhook-Secret"] = settings.webhook_secret.get_secret_value()
        yield test_client


@pytest.fixture
def db(settings, client):
    conn = connect(settings.db_path)
    yield conn
    conn.close()


def send(client, text: str) -> int:
    response = client.post("/sms", content=text, headers={"Content-Type": "text/plain"})
    assert response.status_code in (200, 202), response.text
    return response.json()["message_id"]


def txn_for(db, message_id: int):
    return db.execute("SELECT * FROM transactions WHERE message_id = ?", (message_id,)).fetchone()


def message(db, message_id: int):
    return db.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()


def test_unknown_merchant_without_llm_goes_to_review(client, db):
    message_id = send(client, load_sms("icici_upi_debit"))
    txn = txn_for(db, message_id)
    assert message(db, message_id)["status"] == "processed"
    assert (txn["kind"], txn["amount_paise"], txn["direction"]) == ("spend", 41200, "debit")
    assert (txn["status"], txn["review_reason"], txn["confidence"]) == (
        "needs_review",
        "llm_unavailable",
        "low",
    )
    assert (txn["merchant_raw"], txn["merchant_norm"], txn["category"]) == ("ZOMATO", "zomato", None)
    assert (txn["reference_no"], txn["parser"], txn["parse_method"]) == ("533412345678", "icici", "regex")
    assert txn["occurred_at"] == message(db, message_id)["received_at"]


def test_known_alias_is_confirmed_without_llm(client, db, categorizer):
    db.execute(
        "INSERT INTO merchant_aliases VALUES ('zomato', 'food_delivery', 'user', '2026-11-29T10:00:00Z')"
    )
    db.commit()
    txn = txn_for(db, send(client, load_sms("icici_upi_debit")))
    assert (txn["status"], txn["category"], txn["confidence"]) == ("confirmed", "food_delivery", "high")
    assert txn["parse_method"] == "regex"
    assert categorizer.calls == []


def test_llm_category_is_confirmed_as_medium_and_cached(client, db, categorizer):
    categorizer.result = CategoryResult(Category.GROCERIES, None)
    first = txn_for(db, send(client, load_sms("hdfc_upi_debit")))
    assert (first["status"], first["category"], first["confidence"]) == ("confirmed", "groceries", "medium")
    assert first["parse_method"] == "llm"
    alias = db.execute(
        "SELECT category, source FROM merchant_aliases WHERE merchant_norm = 'blinkit'"
    ).fetchone()
    assert tuple(alias) == ("groceries", "llm")
    send(
        client, load_sms("hdfc_upi_debit").replace("236.00", "420.00").replace("533411112222", "533411113333")
    )
    assert categorizer.calls == ["blinkit.payu@axisbank"]


@pytest.mark.parametrize(
    ("result", "reason"),
    [
        (CategoryResult(Category.OTHER, None), "llm_other"),
        (CategoryResult(None, ReviewReason.LLM_INVALID), "llm_invalid"),
    ],
)
def test_llm_other_or_invalid_goes_to_review(client, db, categorizer, result, reason):
    categorizer.result = result
    txn = txn_for(db, send(client, load_sms("hdfc_card_spend")))
    assert (txn["status"], txn["review_reason"], txn["category"]) == ("needs_review", reason, None)
    assert db.execute("SELECT COUNT(*) FROM merchant_aliases").fetchone()[0] == 0


@pytest.mark.parametrize(
    ("name", "reason"),
    [("icici_p2p_debit", "person_to_person"), ("pns_debit", "generic_parser")],
)
def test_structural_review_skips_the_llm(client, db, categorizer, name, reason):
    txn = txn_for(db, send(client, load_sms(name)))
    assert (txn["status"], txn["review_reason"], txn["confidence"]) == ("needs_review", reason, "low")
    assert categorizer.calls == []


def test_remembered_answer_stops_person_to_person_review(client, db, categorizer):
    db.execute(
        "INSERT INTO merchant_aliases VALUES ('ravi kumar sh', 'eating_out', 'user', '2026-11-29T10:00:00Z')"
    )
    db.commit()
    txn = txn_for(db, send(client, load_sms("icici_p2p_debit")))
    assert (txn["status"], txn["category"], txn["review_reason"]) == ("confirmed", "eating_out", None)
    assert categorizer.calls == []


@pytest.mark.parametrize(
    ("name", "kind", "amount"),
    [
        ("hdfc_card_bill", "card_bill_payment", 250000),
        ("salary_credit", "income", 8500000),
        ("hdfc_refund", "refund", -29900),
    ],
)
def test_kinds_and_refund_sign(client, db, name, kind, amount):
    txn = txn_for(db, send(client, load_sms(name)))
    assert (txn["kind"], txn["amount_paise"]) == (kind, amount)


def test_excluded_kind_is_confirmed_without_category(client, db, categorizer):
    txn = txn_for(db, send(client, load_sms("hdfc_card_bill")))
    assert (txn["status"], txn["category"], txn["confidence"]) == ("confirmed", None, "high")
    assert categorizer.calls == []


def test_own_name_is_a_self_transfer(client, db):
    sms = (
        "ICICI Bank Acct XX567 debited for Rs 5000.00 on 01-Nov-26; PRIYA SHARMA credited. UPI:533400001111."
    )
    txn = txn_for(db, send(client, sms))
    assert (txn["kind"], txn["status"]) == ("self_transfer", "confirmed")


def test_same_upi_reference_from_another_sms_is_a_duplicate(client, db, categorizer):
    first = send(client, load_sms("hdfc_upi_debit"))
    app_sms = "Paid Rs.236.00 to Blinkit via UPI from A/c XX1234. UPI Ref No 533411112222."
    second = send(client, app_sms)
    assert message(db, second)["status"] == "duplicate"
    assert txn_for(db, second) is None
    assert db.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1
    assert txn_for(db, first) is not None
    assert len(categorizer.calls) == 1


def seed_chat_transaction(db, amount_paise: int, received_at: str) -> int:
    msg_id = db.execute(
        "INSERT INTO messages (source, redacted_text, dedupe_hmac, received_at, status) "
        "VALUES ('chat', 'spent 412 on zomato', ?, ?, 'processed') RETURNING id",
        ("c" * 64, received_at),
    ).fetchone()[0]
    txn_id = db.execute(
        "INSERT INTO transactions (message_id, amount_paise, direction, kind, category, merchant_raw, "
        "merchant_norm, parse_method, confidence, status, occurred_at) "
        "VALUES (?, ?, 'debit', 'spend', 'food_delivery', 'zomato', 'zomato', 'user', 'high', "
        "'confirmed', ?) RETURNING id",
        (msg_id, amount_paise, received_at),
    ).fetchone()[0]
    db.commit()
    return txn_id


def test_sms_matching_a_chat_entry_on_the_same_ist_day_is_a_possible_duplicate(client, db, settings):
    message_id = send(client, load_sms("icici_upi_debit"))
    db.execute("UPDATE messages SET received_at = '2026-11-28T18:00:00Z' WHERE id = ?", (message_id,))
    db.execute("DELETE FROM transactions")
    db.execute("UPDATE messages SET status = 'received' WHERE id = ?", (message_id,))
    db.commit()
    chat_txn = seed_chat_transaction(db, 41200, "2026-11-28T05:00:00Z")
    process_message(settings.db_path, message_id, settings, FakeCategorizer(UNAVAILABLE), LogNotifier())
    txn = txn_for(db, message_id)
    assert (txn["status"], txn["review_reason"], txn["duplicate_of"]) == (
        "needs_review",
        "possible_duplicate",
        chat_txn,
    )


def test_chat_entry_on_the_previous_ist_day_is_not_a_duplicate(client, db, settings):
    message_id = send(client, load_sms("icici_upi_debit"))
    db.execute("UPDATE messages SET received_at = '2026-11-28T18:35:00Z' WHERE id = ?", (message_id,))
    db.execute("DELETE FROM transactions")
    db.execute("UPDATE messages SET status = 'received' WHERE id = ?", (message_id,))
    db.commit()
    seed_chat_transaction(db, 41200, "2026-11-28T18:28:00Z")
    process_message(settings.db_path, message_id, settings, FakeCategorizer(UNAVAILABLE), LogNotifier())
    assert txn_for(db, message_id)["review_reason"] == "llm_unavailable"


def test_processing_error_marks_message_failed(client, db, categorizer):
    categorizer.result = RuntimeError("boom")
    message_id = send(client, load_sms("hdfc_card_spend"))
    row = message(db, message_id)
    assert (row["status"], row["attempts"], row["last_error"]) == ("failed", 1, "RuntimeError")
    assert txn_for(db, message_id) is None


def test_processing_twice_creates_one_transaction(client, db, settings):
    message_id = send(client, load_sms("icici_upi_debit"))
    process_message(settings.db_path, message_id, settings, FakeCategorizer(UNAVAILABLE), LogNotifier())
    assert db.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1


def test_filtered_message_is_not_processed(client, db):
    message_id = send(client, load_sms("otp_transaction"))
    assert message(db, message_id)["status"] == "filtered"
    assert txn_for(db, message_id) is None
