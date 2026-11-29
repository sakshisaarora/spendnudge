from fastapi.testclient import TestClient
from pydantic import SecretStr
from telegram.error import TimedOut

from spendnudge import main
from tests.conftest import load_sms


class UnreachableBot:
    running = False

    def __init__(self):
        self.shut_down = False

    async def initialize(self):
        raise TimedOut()

    async def shutdown(self):
        self.shut_down = True


def test_telegram_down_at_startup_does_not_stop_sms_ingest(settings, monkeypatch):
    bot = UnreachableBot()
    monkeypatch.setattr(main, "build_bot", lambda *args: bot)
    configured = settings.model_copy(
        update={"telegram_bot_token": SecretStr("123456:test-token-not-real"), "telegram_chat_id": 42}
    )
    app = main.create_app(configured, notifier=main.LogNotifier())
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        response = client.post(
            "/sms",
            content=load_sms("icici_upi_debit"),
            headers={"X-Webhook-Secret": settings.webhook_secret.get_secret_value()},
        )
        assert response.status_code == 202
    assert bot.shut_down
