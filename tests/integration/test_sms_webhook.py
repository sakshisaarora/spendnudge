import pytest
from fastapi.testclient import TestClient

from spendnudge.main import create_app
from spendnudge.storage.db import connect
from tests.conftest import load_sms


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as test_client:
        test_client.headers["X-Webhook-Secret"] = settings.webhook_secret.get_secret_value()
        yield test_client


@pytest.fixture
def db(settings, client):
    conn = connect(settings.db_path)
    yield conn
    conn.close()


def post(client, text: str | bytes, **headers):
    return client.post("/sms", content=text, headers={"Content-Type": "text/plain", **headers})


def test_missing_secret_is_rejected(client, db):
    del client.headers["X-Webhook-Secret"]
    assert post(client, load_sms("hdfc_upi_debit")).status_code == 401
    assert db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0


def test_wrong_secret_is_rejected(client):
    assert post(client, load_sms("hdfc_upi_debit"), **{"X-Webhook-Secret": "wrong"}).status_code == 401


@pytest.mark.parametrize("body", ["", "   \n  "])
def test_empty_body_is_rejected(client, body):
    response = post(client, body)
    assert response.status_code == 400
    assert response.json() == {"error": "empty"}


def test_oversized_body_is_rejected(client, db):
    assert post(client, "Rs 1 debited " + "x" * 2048).status_code == 413
    assert db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0


def test_non_utf8_body_is_rejected(client):
    assert post(client, b"\xff\xfe debited").status_code == 400


def test_payment_is_stored_redacted_with_account_label(client, db):
    response = post(client, load_sms("hdfc_upi_debit"))
    assert response.status_code == 202
    assert response.json()["status"] == "received"
    row = db.execute("SELECT * FROM messages WHERE id = ?", (response.json()["message_id"],)).fetchone()
    assert row["status"] == "processed"
    assert row["source"] == "sms"
    assert row["account_label"] == "hdfc_savings"
    assert "XX1234" not in row["redacted_text"]
    assert "[ACCT]" in row["redacted_text"]
    assert row["received_at"].endswith("Z")


def test_otp_is_stored_as_filtered_with_code_masked(client, db):
    response = post(client, load_sms("otp_transaction"))
    assert response.status_code == 202
    assert response.json()["status"] == "filtered"
    row = db.execute("SELECT * FROM messages WHERE id = ?", (response.json()["message_id"],)).fetchone()
    assert (row["status"], row["filter_reason"]) == ("filtered", "otp")
    assert "482913" not in row["redacted_text"]


def test_same_sms_twice_is_a_duplicate(client, db):
    first = post(client, load_sms("icici_upi_debit"))
    second = post(client, "  " + load_sms("icici_upi_debit") + "\n")
    assert second.status_code == 200
    assert second.json() == {"status": "duplicate", "message_id": first.json()["message_id"]}
    assert db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1


def test_payments_differing_only_in_balance_are_both_stored(client, db):
    post(client, "Rs 20.00 debited from A/c XX1234 to VPA tea@ybl. Avl Bal: Rs 1,000.00")
    response = post(client, "Rs 20.00 debited from A/c XX1234 to VPA tea@ybl. Avl Bal: Rs 980.00")
    assert response.status_code == 202
    rows = db.execute("SELECT redacted_text FROM messages").fetchall()
    assert len(rows) == 2
    assert rows[0]["redacted_text"] == rows[1]["redacted_text"]
