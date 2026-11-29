import json
import logging

import httpx
import pytest
from pydantic import SecretStr
from telegram import Update

from spendnudge.bot.handlers import build_bot, owner_filter
from spendnudge.main import configure_logging
from spendnudge.notify.base import Button, LogNotifier
from spendnudge.notify.telegram import TelegramNotifier
from spendnudge.pipeline import no_llm

TOKEN = "123456:test-token-not-real"
OK = httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})


class Script:
    def __init__(self, *steps):
        self.steps = list(steps)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def make(script: Script) -> tuple[TelegramNotifier, list[float]]:
    waits: list[float] = []
    notifier = TelegramNotifier(
        token=TOKEN, chat_id=42, transport=httpx.MockTransport(script), sleep=waits.append
    )
    return notifier, waits


def test_send_posts_text_to_the_owner_chat():
    script = Script(OK)
    notifier, waits = make(script)
    assert notifier.send("Rs 412 at ZOMATO") is True
    [request] = script.requests
    assert request.url.path == f"/bot{TOKEN}/sendMessage"
    assert json.loads(request.content) == {"chat_id": 42, "text": "Rs 412 at ZOMATO"}
    assert waits == []


def test_buttons_are_sent_as_an_inline_keyboard():
    script = Script(OK)
    notifier, _ = make(script)
    notifier.send("what was this?", [[Button("Groceries", "r:1:groceries"), Button("Other", "r:1:other")]])
    [request] = script.requests
    assert json.loads(request.content)["reply_markup"] == {
        "inline_keyboard": [
            [
                {"text": "Groceries", "callback_data": "r:1:groceries"},
                {"text": "Other", "callback_data": "r:1:other"},
            ]
        ]
    }


def test_rate_limit_waits_for_retry_after_then_sends():
    limited = httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 3}})
    notifier, waits = make(Script(limited, OK))
    assert notifier.send("hi") is True
    assert waits == [3.0]


def test_retry_after_is_capped():
    limited = httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 600}})
    notifier, waits = make(Script(limited, OK))
    notifier.send("hi")
    assert waits == [10.0]


@pytest.mark.parametrize(
    "first", [httpx.ConnectError("offline"), httpx.ReadTimeout("slow"), httpx.Response(502)]
)
def test_transient_failures_are_retried(first):
    notifier, waits = make(Script(first, OK))
    assert notifier.send("hi") is True
    assert waits == [1.0]


def test_gives_up_after_two_retries_without_raising():
    notifier, waits = make(Script(*[httpx.Response(500) for _ in range(3)]))
    assert notifier.send("hi") is False
    assert waits == [1.0, 2.0]


def test_client_error_is_not_retried():
    notifier, waits = make(Script(httpx.Response(400, json={"ok": False})))
    assert notifier.send("hi") is False
    assert waits == []


def test_failure_logs_never_contain_the_token(caplog):
    notifier, _ = make(Script(*[httpx.ConnectError(f"cannot reach /bot{TOKEN}") for _ in range(3)]))
    with caplog.at_level(logging.DEBUG):
        notifier.send("hi")
    assert caplog.records
    assert all(
        TOKEN not in record.getMessage() + str(getattr(record, "fields", "")) for record in caplog.records
    )


def test_httpx_request_logs_are_silenced():
    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    try:
        configure_logging()
        assert logging.getLogger("httpx").getEffectiveLevel() > logging.INFO
    finally:
        root.handlers, root.level = saved


def test_log_notifier_reports_not_sent():
    assert LogNotifier().send("hi") is False


def _update(chat_id: int) -> Update:
    return Update.de_json(
        {
            "update_id": 1,
            "message": {
                "message_id": 7,
                "date": 1764400000,
                "chat": {"id": chat_id, "type": "private"},
                "text": "/start",
            },
        },
        None,
    )


def test_owner_filter_accepts_only_the_configured_chat():
    owner = owner_filter(42)
    assert owner.check_update(_update(42))
    assert not owner.check_update(_update(99))


def test_bot_builds_without_network(settings):
    configured = settings.model_copy(update={"telegram_bot_token": SecretStr(TOKEN), "telegram_chat_id": 42})
    bot = build_bot(configured, no_llm, LogNotifier())
    assert any(handlers for handlers in bot.handlers.values())
