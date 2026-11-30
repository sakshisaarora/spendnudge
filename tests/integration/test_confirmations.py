import pytest
from fastapi.testclient import TestClient

from spendnudge import main, pipeline
from spendnudge.domain.models import Category, CategoryResult, ReviewReason
from spendnudge.main import create_app
from spendnudge.storage.db import connect, init_db
from tests.conftest import load_sms

NOON_IST = "2026-11-29T06:30:00Z"


# These tests check confirmation wording; a food order at 23:00-04:00 IST would add a late-night nudge.
@pytest.fixture(autouse=True)
def daytime(monkeypatch):
    monkeypatch.setattr(main, "utc_now", lambda: NOON_IST)
    monkeypatch.setattr(pipeline, "utc_now", lambda: NOON_IST)


class FakeNotifier:
    def __init__(self, delivers: bool = True):
        self.delivers = delivers
        self.sent: list[str] = []
        self.buttons: list = []

    def send(self, text: str, buttons=()) -> bool:
        self.sent.append(text)
        self.buttons.append(buttons)
        return self.delivers


def post_all(settings, notifier, categorizer, *fixtures: str) -> None:
    app = create_app(settings, categorizer=categorizer, notifier=notifier)
    with TestClient(app) as client:
        client.headers["X-Webhook-Secret"] = settings.webhook_secret.get_secret_value()
        for name in fixtures:
            response = client.post("/sms", content=load_sms(name))
            assert response.status_code in (200, 202), response.text


def unavailable(merchant: str) -> CategoryResult:
    return CategoryResult(None, ReviewReason.LLM_UNAVAILABLE)


def food_delivery(merchant: str) -> CategoryResult:
    return CategoryResult(Category.FOOD_DELIVERY, None)


def test_review_item_is_asked_about_with_category_buttons(settings):
    notifier = FakeNotifier()
    post_all(settings, notifier, unavailable, "icici_upi_debit")
    assert notifier.sent == ["Rs 412 to ZOMATO, what was this?"]
    [rows] = notifier.buttons
    labels = [b.label for row in rows for b in row]
    assert labels == [
        "Food delivery",
        "Eating out",
        "Groceries",
        "Shopping",
        "Transport",
        "Bills",
        "Entertainment",
        "Other",
    ]
    assert all(len(row) <= 2 for row in rows)
    assert all(b.data.startswith("r:") and len(b.data.encode()) <= 64 for row in rows for b in row)


def test_llm_category_is_marked_as_guessed(settings):
    notifier = FakeNotifier()
    post_all(settings, notifier, food_delivery, "hdfc_card_spend")
    assert notifier.sent == ["Rs 899 at SWIGGY: food delivery (guessed)"]


def test_known_alias_is_confirmed_plainly(settings):
    conn = connect(settings.db_path)
    try:
        init_db(conn)
        conn.execute(
            "INSERT INTO merchant_aliases VALUES ('zomato', 'food_delivery', 'user', '2026-11-29T10:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()
    notifier = FakeNotifier()
    post_all(settings, notifier, unavailable, "icici_upi_debit")
    assert notifier.sent == ["Rs 412 at ZOMATO: food delivery"]


def test_refund_is_reported_as_a_refund(settings):
    notifier = FakeNotifier()
    post_all(settings, notifier, food_delivery, "hdfc_refund")
    assert notifier.sent == ["Refund Rs 299 from ZOMATO LTD: food delivery (guessed)"]


@pytest.mark.parametrize("fixture", ["salary_credit", "hdfc_card_bill", "otp_login", "promo_cashback"])
def test_uncounted_and_filtered_messages_send_nothing(settings, fixture):
    notifier = FakeNotifier()
    post_all(settings, notifier, unavailable, fixture)
    assert notifier.sent == []


def test_duplicate_sms_is_confirmed_once(settings):
    notifier = FakeNotifier()
    post_all(settings, notifier, unavailable, "icici_upi_debit", "icici_upi_debit")
    assert len(notifier.sent) == 1


def test_failed_delivery_does_not_fail_processing(settings):
    post_all(settings, FakeNotifier(delivers=False), unavailable, "icici_upi_debit")
    conn = connect(settings.db_path)
    try:
        assert conn.execute("SELECT status FROM messages").fetchone()["status"] == "processed"
    finally:
        conn.close()
