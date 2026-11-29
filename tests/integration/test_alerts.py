from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest

from spendnudge import pipeline
from spendnudge.jobs.retry_sweep import resend_alerts
from spendnudge.storage import repository as repo
from spendnudge.storage.db import connect, format_utc, init_db
from tests.conftest import load_sms
from tests.integration.test_chat_entries import send_chat
from tests.integration.test_confirmations import FakeNotifier
from tests.integration.test_review_flow import OWNER, button_data, receive, tap

FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class Clock:
    """Stands in for the pipeline's processing time; each payment is processed a minute after it arrives."""

    def __init__(self):
        self.now = "2026-11-28T00:00:00Z"

    def __call__(self) -> str:
        return self.now

    def at(self, timestamp: str, delay: timedelta = timedelta(minutes=1)) -> None:
        self.now = format_utc(datetime.strptime(timestamp, FORMAT).replace(tzinfo=UTC) + delay)


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(pipeline, "utc_now", clock)
    return clock


@pytest.fixture
def owner_settings(settings):
    return settings.model_copy(update={"telegram_chat_id": OWNER})


@pytest.fixture
def db(owner_settings):
    conn = connect(owner_settings.db_path)
    init_db(conn)
    conn.execute(
        "INSERT INTO merchant_aliases VALUES ('zomato', 'food_delivery', 'user', '2026-11-01T00:00:00Z')"
    )
    conn.commit()
    yield conn
    conn.close()


def sms(settings, notifier, clock, name: str, at: str) -> None:
    clock.at(at)
    receive(settings, notifier, load_sms(name), received_at=at)


def chat(settings, notifier, clock, text: str, message_id: int, at: str) -> None:
    clock.at(at)
    send_chat(
        settings,
        notifier,
        text,
        message_id=message_id,
        date=datetime.strptime(at, FORMAT).replace(tzinfo=UTC),
    )


def alerts(db):
    return db.execute("SELECT * FROM alerts ORDER BY id").fetchall()


def set_budget(db, rupees: int) -> None:
    with db:
        repo.set_monthly_budget(db, rupees * 100, "2026-11-01T00:00:00Z")


def test_seeded_month_triggers_each_rule_exactly_once(owner_settings, db, clock):
    set_budget(db, 5000)
    notifier = FakeNotifier()
    sms(owner_settings, notifier, clock, "icici_upi_debit", "2026-11-28T08:00:00Z")  # Rs 412 food, 8%
    sms(owner_settings, notifier, clock, "hdfc_card_spend", "2026-11-28T10:05:00Z")  # Rs 899 unreviewed, 26%
    chat(owner_settings, notifier, clock, "spent 1,200 on zomato", 1, "2026-11-28T12:00:00Z")  # 2nd food, 50%
    chat(
        owner_settings, notifier, clock, "spent 300 on zomato", 2, "2026-11-28T18:00:00Z"
    )  # 23:30 IST, 3rd food
    chat(
        owner_settings, notifier, clock, "spent 1,500 on decathlon", 3, "2026-11-29T05:00:00Z"
    )  # unreviewed, 86%
    chat(owner_settings, notifier, clock, "spent 900 on rent", 4, "2026-11-29T06:00:00Z")  # 104%

    rows = alerts(db)
    assert Counter(r["rule"] for r in rows) == {
        "budget_threshold": 3,
        "food_delivery_2nd": 1,
        "late_night": 1,
        "large_spend": 2,
    }
    assert [r["alert_key"] for r in rows if r["rule"] == "budget_threshold"] == [
        "budget_threshold:2026-11:50",
        "budget_threshold:2026-11:80",
        "budget_threshold:2026-11:100",
    ]
    assert {r["status"] for r in rows} == {"sent"}
    assert all(notifier.sent.count(r["body"]) == 1 for r in rows)

    for (transaction_id,) in db.execute("SELECT id FROM transactions").fetchall():
        assert pipeline.raise_alerts(db, transaction_id, owner_settings, clock()) == []
    assert len(alerts(db)) == len(rows)


def test_alert_follows_the_confirmation(owner_settings, db, clock):
    notifier = FakeNotifier()
    chat(owner_settings, notifier, clock, "spent 1,200 on zomato", 1, "2026-11-28T08:00:00Z")
    assert notifier.sent == ["Rs 1,200 at zomato: food delivery", "Large spend: Rs 1,200 at zomato."]


def test_roast_mode_changes_only_the_wording(owner_settings, db, clock):
    with db:
        repo.set_roast_mode(db, True, "2026-11-01T00:00:00Z")
    notifier = FakeNotifier()
    chat(owner_settings, notifier, clock, "spent 1,200 on zomato", 1, "2026-11-28T08:00:00Z")
    [alert] = alerts(db)
    assert (alert["alert_key"], alert["body"]) == (
        "large_spend:1",
        "Rs 1,200 in one go at zomato. Bold move.",
    )


def test_telegram_down_keeps_the_alert_pending_until_the_resend_sweep(owner_settings, db, clock):
    chat(
        owner_settings,
        FakeNotifier(delivers=False),
        clock,
        "spent 1,200 on zomato",
        1,
        "2026-11-28T08:00:00Z",
    )
    [alert] = alerts(db)
    assert (alert["status"], alert["attempts"]) == ("pending", 1)
    created = datetime.strptime(alert["created_at"], FORMAT).replace(tzinfo=UTC)

    back = FakeNotifier()
    assert resend_alerts(owner_settings, back, now=created + timedelta(minutes=1)) == 0
    assert resend_alerts(owner_settings, back, now=created + timedelta(minutes=3)) == 1
    assert back.sent == ["Large spend: Rs 1,200 at zomato."]
    [alert] = alerts(db)
    assert (alert["status"], alert["attempts"]) == ("sent", 2)
    assert resend_alerts(owner_settings, back, now=created + timedelta(minutes=4)) == 0


def test_alert_pending_for_over_an_hour_is_not_sent_late(owner_settings, db, clock):
    chat(
        owner_settings,
        FakeNotifier(delivers=False),
        clock,
        "spent 1,200 on zomato",
        1,
        "2026-11-28T08:00:00Z",
    )
    created = datetime.strptime(alerts(db)[0]["created_at"], FORMAT).replace(tzinfo=UTC)
    back = FakeNotifier()
    assert resend_alerts(owner_settings, back, now=created + timedelta(minutes=61)) == 0
    assert (back.sent, alerts(db)[0]["status"]) == ([], "pending")


def test_person_to_person_alert_is_released_when_answered_as_spending(owner_settings, db, clock):
    notifier = FakeNotifier()
    chat(owner_settings, notifier, clock, "paid 1,500 to Ramesh Kumar", 1, "2026-11-28T08:00:00Z")
    assert alerts(db) == []
    clock.at("2026-11-28T08:00:00Z", delay=timedelta(minutes=5))
    tap(owner_settings, button_data(notifier, "Shopping"), notifier=notifier)
    assert [a["alert_key"] for a in alerts(db)] == ["large_spend:1"]
    assert notifier.sent[-1] == "Large spend: Rs 1,500 at Ramesh Kumar."


def test_own_transfer_answer_raises_nothing(owner_settings, db, clock):
    notifier = FakeNotifier()
    chat(owner_settings, notifier, clock, "paid 1,500 to Ramesh Kumar", 1, "2026-11-28T08:00:00Z")
    tap(owner_settings, button_data(notifier, "My own transfer"), notifier=notifier)
    assert alerts(db) == []


def test_review_answered_more_than_an_hour_later_raises_nothing(owner_settings, db, clock):
    notifier = FakeNotifier()
    chat(owner_settings, notifier, clock, "paid 1,500 to Ramesh Kumar", 1, "2026-11-28T08:00:00Z")
    clock.at("2026-11-28T08:00:00Z", delay=timedelta(hours=2))
    tap(owner_settings, button_data(notifier, "Shopping"), notifier=notifier)
    assert alerts(db) == []


def test_answering_a_review_can_make_it_the_second_food_order(owner_settings, db, clock):
    notifier = FakeNotifier()
    sms(owner_settings, notifier, clock, "icici_upi_debit", "2026-11-28T08:00:00Z")
    sms(owner_settings, notifier, clock, "hdfc_card_spend", "2026-11-28T10:05:00Z")
    assert alerts(db) == []
    tap(owner_settings, button_data(notifier, "Food delivery"), notifier=notifier)
    assert [a["alert_key"] for a in alerts(db)] == ["food_delivery_2nd:2026-11-28"]
    assert notifier.sent[-1] == "Second food order today: Rs 899 at SWIGGY."
