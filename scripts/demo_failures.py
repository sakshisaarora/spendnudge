"""Show every failure mode in intent.md section 8 being handled, offline, in a few seconds.

Usage:
    python scripts/demo_failures.py

Each scenario runs the real app or pipeline against a fresh temporary database. Telegram is replaced by
a recorder; the LLM is a fake, or the real Gemini client over a scripted transport for the LLM failures.
No network, no keys. Exit code is 1 if any check fails.
"""

import secrets
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from spendnudge import pipeline
from spendnudge.config import Settings
from spendnudge.domain.ist import ist_day_bounds, ist_month_bounds
from spendnudge.domain.models import Category, CategoryResult, ReviewReason
from spendnudge.domain.money import format_rupees
from spendnudge.domain.totals import summarize
from spendnudge.jobs.retry_sweep import resend_alerts
from spendnudge.llm.client import GeminiCategorizer
from spendnudge.main import create_app
from spendnudge.storage import repository as repo
from spendnudge.storage.db import connect, utc_now

SMS = {
    "zomato": "ICICI Bank Acct XX567 debited for Rs 412.00 on 28-Nov-26; ZOMATO credited. UPI:533412345678. "
    "Call 18002662 for dispute.",
    "blinkit": "Rs.236.00 debited from A/c XX1234 on 28-11-26 to VPA blinkit.payu@axisbank "
    "(UPI Ref 533411112222). Not you? Call 18002586161",
    "swiggy": "INR 899.00 spent on your Credit Card XX9876 at SWIGGY on 28/11/2026 23:58. "
    "Avl Lmt: INR 45,210.50",
    "amazon_large": "INR 1,899.00 spent on your Credit Card XX9876 at AMAZON on 28/11/2026 20:10. "
    "Avl Lmt: INR 44,210.50",
    "newstore": "INR 1,250.00 spent on your Credit Card XX9876 at NEWSTORE on 28/11/2026 12:00. "
    "Avl Lmt: INR 43,000.00",
    "refund": "Rs 299.00 credited to your A/c XX1234 on 28-11-26 towards refund from ZOMATO LTD. "
    "UPI Ref 533455556666.",
    "pns": "P&S Bank- A/c **4321 Debited with Rs 59-UPI/DR/533477778888/G on 28-11-26.(CLR BAL 1,234.50CR).",
    "otp": "482913 is your OTP for a transaction of Rs 899.00 at SWIGGY on HDFC Bank Card XX9876. "
    "Valid for 5 mins. Do not share it with anyone.",
    "promo": "Flat 20% cashback up to Rs 150 on Zomato orders with HDFC Bank cards. T&C apply.",
}

Check = tuple[str, bool]


class Recorder:
    """Stands in for Telegram; `delivers=False` simulates an outage."""

    def __init__(self) -> None:
        self.delivers = True
        self.sent: list[str] = []

    def send(self, text: str, buttons=()) -> bool:
        if self.delivers:
            self.sent.append(text)
        return self.delivers


def guess(category: Category) -> Callable[[str], CategoryResult]:
    return lambda merchant: CategoryResult(category, None)


def unavailable(merchant: str) -> CategoryResult:
    return CategoryResult(None, ReviewReason.LLM_UNAVAILABLE)


class Env:
    def __init__(self, categorizer, notifier: Recorder, client: TestClient):
        self.settings = client.app.state.settings
        self.categorizer = categorizer
        self.notifier = notifier
        self.client = client

    def post(self, text: str, secret: str | None = None) -> tuple[int, str]:
        secret = secret or self.settings.webhook_secret.get_secret_value()
        response = self.client.post("/sms", content=text, headers={"X-Webhook-Secret": secret})
        return response.status_code, response.json().get("status", response.json().get("error"))

    def rows(self, sql: str, params: tuple = ()) -> list:
        conn = connect(self.settings.db_path)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def write(self, action: Callable) -> None:
        conn = connect(self.settings.db_path)
        try:
            with conn:
                action(conn)
        finally:
            conn.close()

    def alias(self, merchant_norm: str, category: str) -> None:
        self.write(lambda conn: repo.upsert_alias(conn, merchant_norm, category, "user", utc_now()))

    def process_at(self, text: str, received_at: str) -> int:
        conn = connect(self.settings.db_path)
        try:
            message_id = pipeline.ingest_sms(conn, text, self.settings, received_at=received_at).message_id
        finally:
            conn.close()
        pipeline.process_message(
            self.settings.db_path, message_id, self.settings, self.categorizer, self.notifier
        )
        return message_id


@contextmanager
def environment(categorizer=unavailable) -> Iterator[Env]:
    with tempfile.TemporaryDirectory() as tmp:
        settings = Settings(
            _env_file=None,
            webhook_secret=secrets.token_urlsafe(24),
            dedupe_hmac_key=secrets.token_urlsafe(24),
            db_path=Path(tmp) / "demo.db",
            own_names=["PRIYA SHARMA"],
            own_vpas=["priya@okicici"],
            account_labels={"1234": "hdfc_savings", "567": "icici_savings"},
        )
        notifier = Recorder()
        with TestClient(create_app(settings, categorizer=categorizer, notifier=notifier)) as client:
            yield Env(categorizer, notifier, client)


def count(env: Env, table: str) -> int:
    return env.rows(f"SELECT COUNT(*) FROM {table}")[0][0]


def duplicate_sms() -> Iterator[Check]:
    with environment() as env:
        first, second = env.post(SMS["zomato"]), env.post(SMS["zomato"])
        yield f"first POST /sms -> {first[0]} {first[1]}", first == (202, "received")
        yield f"same SMS again -> {second[0]} {second[1]}", second == (200, "duplicate")
        yield f"transactions stored: {count(env, 'transactions')}", count(env, "transactions") == 1


def sms_plus_chat() -> Iterator[Check]:
    with environment() as env:
        env.post(SMS["zomato"])
        conn = connect(env.settings.db_path)
        try:
            chat = pipeline.ingest_chat(
                conn,
                "spent 412 on zomato",
                env.settings,
                chat_id=1,
                telegram_message_id=1,
                received_at=utc_now(),
            )
        finally:
            conn.close()
        pipeline.process_message(
            env.settings.db_path, chat.message_id, env.settings, unavailable, env.notifier
        )
        [row] = env.rows(
            "SELECT review_reason, duplicate_of FROM transactions WHERE message_id = ?", (chat.message_id,)
        )
        yield "SMS for Rs 412 at ZOMATO, then chat 'spent 412 on zomato' the same IST day", True
        yield (
            f"chat entry stored as needs_review, reason {row['review_reason']}",
            row["review_reason"] == "possible_duplicate",
        )
        asked = env.notifier.sent[-1]
        yield f'bot asks: "{asked[:60]}..."', "may already be logged" in asked


def otp_and_promo() -> Iterator[Check]:
    with environment() as env:
        otp, promo = env.post(SMS["otp"]), env.post(SMS["promo"])
        yield f"OTP SMS -> {otp[0]} {otp[1]}", otp == (202, "filtered")
        yield f"promo SMS -> {promo[0]} {promo[1]}", promo == (202, "filtered")
        stored = env.rows("SELECT redacted_text FROM messages WHERE filter_reason = 'otp'")[0][0]
        yield "kept only as a redacted record, OTP code masked", "482913" not in stored and "[CODE]" in stored
        yield f"transactions stored: {count(env, 'transactions')}", count(env, "transactions") == 0


def unparseable_format() -> Iterator[Check]:
    with environment() as env:
        env.post(SMS["pns"])
        [row] = env.rows("SELECT parser, status, review_reason, amount_paise FROM transactions")
        yield "P&S Bank SMS (no dedicated parser, no payee name)", True
        yield (
            f"generic parser read the amount: {format_rupees(row['amount_paise'])}",
            row["amount_paise"] == 5900,
        )
        yield f"stored as {row['status']} ({row['review_reason']})", row["review_reason"] == "generic_parser"
        yield "redacted message kept for a future re-parse", count(env, "messages") == 1


def unknown_merchant() -> Iterator[Check]:
    with environment(categorizer=guess(Category.SHOPPING)) as env:
        env.post(SMS["newstore"])
        [row] = env.rows("SELECT category, parse_method, confidence, status FROM transactions")
        yield "card spend at NEWSTORE, never seen before", True
        yield (
            f"LLM guessed {row['category']}: "
            f"parse_method {row['parse_method']}, confidence {row['confidence']}",
            (row["parse_method"], row["confidence"]) == ("llm", "medium"),
        )
        yield f'confirmation says so: "{env.notifier.sent[0]}"', "(guessed)" in env.notifier.sent[0]
        alias = env.rows("SELECT source FROM merchant_aliases WHERE merchant_norm = 'newstore'")
        yield (
            "answer cached as an llm alias, so the next NEWSTORE payment needs no call",
            alias[0][0] == "llm",
        )


def llm_failures() -> Iterator[Check]:
    def gemini(handler) -> GeminiCategorizer:
        return GeminiCategorizer(
            api_key="demo-key-not-real",
            model="gemini-3.5-flash-lite",
            transport=httpx.MockTransport(handler),
            sleep=lambda seconds: None,
        )

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    def invalid(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "not json"}]}}]})

    for label, handler, reason, attempts in (
        ("timeout on every attempt", timeout, "llm_unavailable", 4),
        ("reply that is not valid JSON", invalid, "llm_invalid", 1),
    ):
        client = gemini(handler)
        try:
            with environment(categorizer=client) as env:
                env.post(SMS["newstore"])
                [row] = env.rows("SELECT status, review_reason, amount_paise FROM transactions")
                calls = env.rows("SELECT outcome FROM llm_calls")
        finally:
            client.close()
        yield (
            f"Gemini {label}: {len(calls)} attempt(s) logged, payment stored as {row['status']} "
            f"({row['review_reason']}), {format_rupees(row['amount_paise'])} not lost",
            (row["review_reason"], len(calls)) == (reason, attempts),
        )


def wrong_secret() -> Iterator[Check]:
    with environment() as env:
        status = env.post(SMS["zomato"], secret="not-the-secret")
        yield (
            f"POST /sms with a wrong X-Webhook-Secret -> {status[0]} {status[1]}",
            status == (401, "unauthorized"),
        )
        yield f"messages stored: {count(env, 'messages')}", count(env, "messages") == 0


def refund() -> Iterator[Check]:
    with environment() as env:
        env.alias("zomato", "food_delivery")
        env.post(SMS["zomato"])
        env.post(SMS["refund"])
        [row] = env.rows("SELECT kind, amount_paise FROM transactions WHERE kind = 'refund'")
        yield (
            f"refund stored as kind {row['kind']}, amount {row['amount_paise']} paise",
            row["amount_paise"] == -29900,
        )
        start, end = ist_month_bounds(utc_now())
        conn = connect(env.settings.db_path)
        try:
            total = summarize(repo.spend_rows(conn, start, end)).total_paise
        finally:
            conn.close()
        yield f"month spend nets it: Rs 412 - Rs 299 = {format_rupees(total)}", total == 11300


def budget_unset_and_changed() -> Iterator[Check]:
    with environment() as env:
        env.alias("zomato", "food_delivery")
        env.alias("blinkit", "groceries")

        def budget_alerts() -> list[str]:
            return [r[0] for r in env.rows("SELECT alert_key FROM alerts WHERE rule = 'budget_threshold'")]

        env.post(SMS["zomato"])
        yield "no budget set: Rs 412 spent, no budget alert", budget_alerts() == []
        env.write(lambda conn: repo.set_monthly_budget(conn, 80000, utc_now()))
        env.post(SMS["blinkit"])
        yield (
            f"budget set to Rs 800, next payment takes it to 81%: {budget_alerts()}",
            (len(budget_alerts()) == 1 and budget_alerts()[0].endswith(":80")),
        )
        env.write(lambda conn: repo.set_monthly_budget(conn, 60000, utc_now()))
        env.post(SMS["swiggy"])
        keys = budget_alerts()
        yield (
            f"budget lowered to Rs 600 mid-month, next payment passes 100%: {keys[-1:]}",
            keys[-1].endswith(":100"),
        )
        yield "the 80% alert already sent is not sent again", len(keys) == 2


def telegram_failure() -> Iterator[Check]:
    with environment() as env:
        # Not food, so only the large-spend rule fires, whatever the hour.
        env.alias("amazon", "shopping")
        env.notifier.delivers = False
        env.post(SMS["amazon_large"])
        [alert] = env.rows("SELECT id, status, attempts, created_at, body FROM alerts")
        yield (
            f"Telegram down: '{alert['body']}' stored as {alert['status']}, attempts {alert['attempts']}",
            (alert["status"] == "pending"),
        )
        env.notifier.delivers = True
        created = datetime.strptime(alert["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        first = resend_alerts(env.settings, env.notifier, now=created + timedelta(minutes=3))
        again = resend_alerts(env.settings, env.notifier, now=created + timedelta(minutes=4))
        yield f"Telegram back, resend sweep delivered {first}", first == 1
        yield (
            f"next sweep delivered {again}: sent exactly once",
            again == 0 and env.notifier.sent.count(alert["body"]) == 1,
        )


def timezone_edge() -> Iterator[Check]:
    with environment() as env:
        env.alias("swiggy", "food_delivery")
        occurred = "2026-11-28T18:28:00Z"  # 23:58 IST on 28 Nov
        message_id = env.process_at(SMS["swiggy"], occurred)
        [txn] = env.rows("SELECT id, occurred_at FROM transactions WHERE message_id = ?", (message_id,))
        same_day = ist_day_bounds("2026-11-28T18:29:00Z")
        next_day = ist_day_bounds("2026-11-28T18:31:00Z")
        yield "Swiggy order at 23:58 IST on 28 Nov (18:28 UTC)", True
        yield (
            "counted in 28 Nov (IST), not 29 Nov",
            same_day[0] <= txn["occurred_at"] < same_day[1]
            and not (next_day[0] <= txn["occurred_at"] < next_day[1]),
        )
        conn = connect(env.settings.db_path)
        try:
            pipeline.raise_alerts(conn, txn["id"], env.settings, "2026-11-28T18:29:00Z")
        finally:
            conn.close()
        keys = [r[0] for r in env.rows("SELECT alert_key FROM alerts")]
        yield f"late-night rule keyed to that night: {keys}", "late_night:2026-11-28" in keys


SCENARIOS: list[tuple[str, Callable[[], Iterator[Check]]]] = [
    ("Duplicate SMS", duplicate_sms),
    ("SMS plus chat entry for the same payment", sms_plus_chat),
    ("OTP or promo SMS reaching the webhook", otp_and_promo),
    ("Unparseable bank format", unparseable_format),
    ("Unknown merchant", unknown_merchant),
    ("LLM timeout or invalid JSON", llm_failures),
    ("Webhook without a valid secret", wrong_secret),
    ("Refund", refund),
    ("Budget unset or changed mid-month", budget_unset_and_changed),
    ("Telegram API failure while sending an alert", telegram_failure),
    ("Timezone edge: order at 11:58 PM IST", timezone_edge),
]


def main() -> int:
    passed = 0
    for number, (title, scenario) in enumerate(SCENARIOS, start=1):
        print(f"{number}. {title}")
        checks = list(scenario())
        for text, ok in checks:
            print(f"   {'ok  ' if ok else 'FAIL'} {text}")
        passed += all(ok for _, ok in checks)
        print()
    print(f"{passed}/{len(SCENARIOS)} failure modes handled")
    return 0 if passed == len(SCENARIOS) else 1


if __name__ == "__main__":
    sys.exit(main())
