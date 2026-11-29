from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from spendnudge.jobs.daily_report import report_time_utc, send_daily_report
from spendnudge.jobs.retry_sweep import resend_alerts
from spendnudge.main import create_app
from spendnudge.notify.base import LogNotifier
from spendnudge.storage import repository as repo
from spendnudge.storage.db import connect, init_db
from tests.conftest import load_sms
from tests.integration.test_confirmations import FakeNotifier
from tests.integration.test_review_flow import receive

REPORT_AT = datetime(2026, 11, 29, 16, 30, tzinfo=UTC)  # 22:00 IST


@pytest.fixture
def db(settings):
    conn = connect(settings.db_path)
    init_db(conn)
    conn.execute(
        "INSERT INTO merchant_aliases VALUES ('zomato', 'food_delivery', 'user', '2026-11-01T00:00:00Z')"
    )
    with conn:
        repo.set_monthly_budget(conn, 500000, "2026-11-01T00:00:00Z")
    yield conn
    conn.close()


@pytest.fixture
def seeded(settings, db):
    quiet = LogNotifier()
    receive(settings, quiet, load_sms("icici_upi_debit"), received_at="2026-11-29T08:00:00Z")
    receive(settings, quiet, load_sms("hdfc_card_spend"), received_at="2026-11-29T10:00:00Z")
    receive(settings, quiet, load_sms("pns_debit"), received_at="2026-11-10T10:00:00Z")


def report_rows(db):
    return db.execute("SELECT * FROM alerts WHERE rule = 'daily_report'").fetchall()


def test_report_covers_today_month_and_open_reviews(settings, seeded, db):
    notifier = FakeNotifier()
    assert send_daily_report(settings, notifier, now=REPORT_AT) is True
    assert notifier.sent == [
        "Daily report, 29 Nov\n"
        "Today: Rs 1,311 across 2 payments\n"
        "food delivery Rs 412\n"
        "unreviewed Rs 899 (1 waiting, /review)\n"
        "November: Rs 1,370 of Rs 5,000 budget (27%)\n"
        "2 payments awaiting review: /review"
    ]
    [row] = report_rows(db)
    assert (row["alert_key"], row["status"], row["transaction_id"]) == (
        "daily_report:2026-11-29",
        "sent",
        None,
    )


def test_report_is_sent_once_per_day(settings, seeded, db):
    notifier = FakeNotifier()
    send_daily_report(settings, notifier, now=REPORT_AT)
    assert send_daily_report(settings, notifier, now=REPORT_AT + timedelta(minutes=20)) is False
    assert len(notifier.sent) == 1
    assert len(report_rows(db)) == 1


def test_report_uses_roast_mode(settings, seeded, db):
    with db:
        repo.set_roast_mode(db, True, "2026-11-01T00:00:00Z")
    notifier = FakeNotifier()
    send_daily_report(settings, notifier, now=REPORT_AT)
    assert notifier.sent[0].splitlines()[-1] == "Still under half the budget. Suspiciously responsible."


def test_report_on_an_empty_day(settings, db):
    notifier = FakeNotifier()
    send_daily_report(settings, notifier, now=REPORT_AT)
    assert notifier.sent == [
        "Daily report, 29 Nov\nToday: nothing logged yet.\nNovember: Rs 0 of Rs 5,000 budget (0%)"
    ]


def test_report_waits_in_the_outbox_when_telegram_is_down(settings, seeded, db):
    assert send_daily_report(settings, FakeNotifier(delivers=False), now=REPORT_AT) is False
    assert report_rows(db)[0]["status"] == "pending"
    back = FakeNotifier()
    assert resend_alerts(settings, back, now=REPORT_AT + timedelta(minutes=3)) == 1
    assert back.sent[0].startswith("Daily report, 29 Nov")
    assert report_rows(db)[0]["status"] == "sent"


@pytest.mark.parametrize(("ist_hour", "utc"), [(22, (16, 30)), (0, (18, 30)), (5, (23, 30)), (6, (0, 30))])
def test_report_hour_in_utc(ist_hour, utc):
    assert report_time_utc(ist_hour) == utc


def test_lifespan_schedules_the_report_at_22_00_ist(settings):
    app = create_app(settings)
    with TestClient(app):
        job = app.state.scheduler.get_job("daily_report")
        assert job.misfire_grace_time == 3600
        fields = {f.name: str(f) for f in job.trigger.fields}
        assert (fields["hour"], fields["minute"]) == ("16", "30")
