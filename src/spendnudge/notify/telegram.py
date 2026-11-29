import logging
import time
from collections.abc import Callable

import httpx

from spendnudge.notify.base import Buttons

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"
MAX_RETRIES = 2
MAX_WAIT_SECONDS = 10


class TelegramNotifier:
    """Sends to the owner's chat through the Bot API.

    Synchronous on purpose: the pipeline runs in worker threads, and a plain HTTP call there avoids
    handing work back to the bot's event loop.
    """

    def __init__(
        self,
        *,
        token: str,
        chat_id: int,
        timeout_seconds: float = 10.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._chat_id = chat_id
        self._sleep = sleep
        # The Bot API puts the token in the URL path, so URLs and exception text are never logged.
        self._client = httpx.Client(
            base_url=f"{TELEGRAM_API}/bot{token}", timeout=timeout_seconds, transport=transport
        )

    def close(self) -> None:
        self._client.close()

    def send(self, text: str, buttons: Buttons = ()) -> bool:
        payload: dict[str, object] = {"chat_id": self._chat_id, "text": text}
        if buttons:
            payload["reply_markup"] = {
                "inline_keyboard": [
                    [{"text": b.label, "callback_data": b.data} for b in row] for row in buttons
                ]
            }
        outcome = "error"
        for attempt in range(1, MAX_RETRIES + 2):
            try:
                response = self._client.post("/sendMessage", json=payload)
            except httpx.TransportError as exc:
                outcome = type(exc).__name__
                wait = 2.0 ** (attempt - 1)
            else:
                if response.status_code == 200:
                    logger.info("telegram sent", extra={"fields": {"attempt": attempt}})
                    return True
                outcome = f"http_{response.status_code}"
                if response.status_code == 429:
                    wait = _retry_after(response) or 2.0 ** (attempt - 1)
                elif response.status_code >= 500:
                    wait = 2.0 ** (attempt - 1)
                else:
                    break
            if attempt > MAX_RETRIES:
                break
            self._sleep(min(wait, MAX_WAIT_SECONDS))
        logger.warning("telegram send failed", extra={"fields": {"attempt": attempt, "outcome": outcome}})
        return False


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.json()["parameters"]["retry_after"])
    except (ValueError, KeyError, TypeError):
        return None
