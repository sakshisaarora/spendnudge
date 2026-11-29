import time
from collections.abc import Callable

import httpx

from spendnudge.domain.models import CategoryResult, LlmCall, ReviewReason
from spendnudge.llm.prompts import build_request
from spendnudge.llm.schemas import parse_category

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta"
MAX_RETRIES = 3
MAX_WAIT_SECONDS = 20.0


class GeminiCategorizer:
    """Merchant string -> category via Gemini, with bounded retries. Never raises for API failures."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        timeout_seconds: float = 10.0,
        price_input_usd_per_m: float = 0.0,
        price_output_usd_per_m: float = 0.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.model = model
        self._prices = (price_input_usd_per_m, price_output_usd_per_m)
        self._sleep = sleep
        # Key in a header, not the URL, so it never lands in logs or tracebacks.
        self._http = httpx.Client(
            base_url=GEMINI_URL,
            timeout=timeout_seconds,
            transport=transport,
            headers={"x-goog-api-key": api_key},
        )

    def close(self) -> None:
        self._http.close()

    def __call__(self, merchant: str) -> CategoryResult:
        payload = build_request(merchant)
        calls: list[LlmCall] = []
        for attempt in range(1, MAX_RETRIES + 2):
            started = time.perf_counter()
            response: httpx.Response | None = None
            try:
                response = self._http.post(f"/models/{self.model}:generateContent", json=payload)
                outcome = _transient_outcome(response.status_code)
            except httpx.TimeoutException:
                outcome = "timeout"
            except httpx.TransportError:
                outcome = "error"
            latency_ms = int((time.perf_counter() - started) * 1000)

            if response is not None and response.status_code == 200:
                body = _json_or_none(response)
                category = parse_category(body)
                calls.append(self._record(attempt, latency_ms, "ok" if category else "invalid", body))
                # Temperature 0 would repeat the same invalid answer, so it is not retried.
                failure = None if category else ReviewReason.LLM_INVALID
                return CategoryResult(category, failure, tuple(calls))

            calls.append(self._record(attempt, latency_ms, outcome or "error", None))
            if outcome is None or attempt > MAX_RETRIES:
                break
            self._sleep(_wait_seconds(response, attempt))
        return CategoryResult(None, ReviewReason.LLM_UNAVAILABLE, tuple(calls))

    def _record(self, attempt: int, latency_ms: int, outcome: str, body: object) -> LlmCall:
        usage = body.get("usageMetadata", {}) if isinstance(body, dict) else None
        if usage is None:
            return LlmCall(self.model, attempt, None, None, None, latency_ms, outcome)
        tokens_in = int(usage.get("promptTokenCount", 0))
        tokens_out = int(usage.get("candidatesTokenCount", 0))
        # Price is USD per million tokens, so tokens * price is already micro-USD.
        cost = round(tokens_in * self._prices[0] + tokens_out * self._prices[1])
        return LlmCall(self.model, attempt, tokens_in, tokens_out, cost, latency_ms, outcome)


def _transient_outcome(status_code: int) -> str | None:
    """Outcome name for a retryable status; None means stop (200 is handled by the caller, 4xx is final)."""
    if status_code == 429:
        return "rate_limited"
    if status_code >= 500:
        return "error"
    return None


def _wait_seconds(response: httpx.Response | None, attempt: int) -> float:
    retry_after = response.headers.get("retry-after") if response is not None else None
    try:
        wait = float(retry_after) if retry_after else 2.0 ** (attempt - 1)
    except ValueError:
        wait = 2.0 ** (attempt - 1)
    return min(wait, MAX_WAIT_SECONDS)


def _json_or_none(response: httpx.Response) -> object:
    try:
        return response.json()
    except ValueError:
        return None
