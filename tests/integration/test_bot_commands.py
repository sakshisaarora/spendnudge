import asyncio
from types import SimpleNamespace

import pytest

from spendnudge.bot.handlers import BUDGET_HINT, ROAST_HINT, budget_handler, roast_handler, summary_handler
from spendnudge.storage.db import connect, init_db
from tests.conftest import load_sms
from tests.integration.test_chat_entries import SENT_AT, FakeMessage, send_chat
from tests.integration.test_confirmations import FakeNotifier
from tests.integration.test_review_flow import receive

NOW = "2026-11-28T12:00:00Z"


@pytest.fixture
def db(settings):
    conn = connect(settings.db_path)
    init_db(conn)
    conn.execute(
        "INSERT INTO merchant_aliases VALUES ('zomato', 'food_delivery', 'user', '2026-11-01T00:00:00Z')"
    )
    conn.commit()
    yield conn
    conn.close()


@pytest.fixture
def seeded(settings, db):
    notifier = FakeNotifier()
    receive(settings, notifier, load_sms("icici_upi_debit"), received_at="2026-11-28T10:00:00Z")
    receive(settings, notifier, load_sms("hdfc_card_spend"), received_at="2026-11-28T10:05:00Z")
    receive(settings, notifier, load_sms("hdfc_refund"), received_at="2026-11-28T11:00:00Z")
    receive(settings, notifier, load_sms("salary_credit"), received_at="2026-11-28T04:00:00Z")
    # 00:15 IST on 1 Nov counts in November; 23:30 IST on 31 Oct does not.
    receive(settings, notifier, load_sms("pns_debit"), received_at="2026-10-31T18:45:00Z")
    receive(settings, notifier, load_sms("hdfc_upi_debit"), received_at="2026-10-31T18:00:00Z")
    db.execute("INSERT INTO merchant_aliases VALUES ('chai', 'eating_out', 'user', '2026-11-01T00:00:00Z')")
    db.commit()
    send_chat(settings, notifier, "spent 250 on chai")


def run(handler, *args: str) -> str:
    message = FakeMessage("/cmd", 1, SENT_AT)
    update = SimpleNamespace(effective_message=message, effective_chat=SimpleNamespace(id=42))
    asyncio.run(handler(update, SimpleNamespace(args=list(args))))
    [reply] = message.replies
    return reply


def test_today_nets_refunds_and_lists_unreviewed(settings, seeded):
    assert run(summary_handler(settings, "today", clock=lambda: NOW)) == (
        "Today: Rs 1,262 across 3 payments\n"
        "eating out Rs 250\n"
        "food delivery Rs 113\n"
        "unreviewed Rs 899 (1 waiting, /review)"
    )


def test_today_with_nothing_logged(settings, db):
    assert run(summary_handler(settings, "today", clock=lambda: NOW)) == "Today: nothing logged yet."


def test_month_without_budget_uses_ist_month_edges(settings, seeded):
    assert run(summary_handler(settings, "month", clock=lambda: NOW)) == (
        "November: Rs 1,321. No budget set: /budget 15000\n"
        "eating out Rs 250\n"
        "food delivery Rs 113\n"
        "unreviewed Rs 958 (2 waiting, /review)"
    )


def test_month_shows_budget_progress_once_set(settings, seeded):
    assert run(budget_handler(settings), "15,000") == "Monthly budget set to Rs 15,000."
    reply = run(summary_handler(settings, "month", clock=lambda: NOW))
    assert reply.splitlines()[0] == "November: Rs 1,321 of Rs 15,000 budget (8%)"


def test_budget_without_amount_shows_current_or_hint(settings, db):
    assert run(budget_handler(settings)) == BUDGET_HINT
    run(budget_handler(settings), "15000")
    assert run(budget_handler(settings)) == "Monthly budget: Rs 15,000"


@pytest.mark.parametrize("args", [("abc",), ("0",), ("-500",), ("15k",)])
def test_invalid_budget_changes_nothing(settings, db, args):
    run(budget_handler(settings), "15000")
    assert run(budget_handler(settings), *args) == BUDGET_HINT
    assert db.execute("SELECT monthly_budget_paise FROM settings").fetchone()[0] == 1500000


def test_roast_mode_toggles_and_reports(settings, db):
    assert run(roast_handler(settings)) == f"Roast mode is off. {ROAST_HINT}"
    assert run(roast_handler(settings), "on") == "Roast mode on."
    assert db.execute("SELECT roast_mode FROM settings").fetchone()[0] == 1
    assert run(roast_handler(settings), "maybe") == ROAST_HINT
    assert db.execute("SELECT roast_mode FROM settings").fetchone()[0] == 1
    assert run(roast_handler(settings), "OFF") == "Roast mode off."
    assert db.execute("SELECT roast_mode FROM settings").fetchone()[0] == 0
