"""Run the eval set through the real pipeline and print the accuracy table.

Usage:
    python -m eval.run_eval              # real Gemini calls (LLM_API_KEY in .env), throttled
    python -m eval.run_eval --no-llm     # parsers, filter, kinds and review only

Each message goes through `ingest_sms` and `process_message` into a temporary database, so the numbers
describe the system as it runs, not a copy of its logic. The latest run is saved to eval/RESULTS.md.
"""

import argparse
import json
import secrets
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from spendnudge.config import Settings
from spendnudge.domain.ist import IST
from spendnudge.domain.models import CategoryResult, LlmCall
from spendnudge.llm.client import GeminiCategorizer
from spendnudge.notify.base import LogNotifier
from spendnudge.pipeline import Categorizer, IngestStatus, ingest_sms, no_llm, process_message
from spendnudge.storage.db import connect, init_db, utc_now

EVAL_DIR = Path(__file__).parent
DATASET = EVAL_DIR / "dataset.jsonl"
RESULTS = EVAL_DIR / "RESULTS.md"
# The free tier allows about 15 requests a minute; spacing calls keeps the run from measuring 429s.
THROTTLE_SECONDS = 4.5


@dataclass(frozen=True)
class Ratio:
    n: int
    d: int

    def __str__(self) -> str:
        if not self.d:
            return f"{self.n}/{self.d} (n/a)"
        return f"{self.n}/{self.d} ({self.n * 100 // self.d}%)"


@dataclass(frozen=True)
class Observed:
    """What the system did with one message."""

    filtered: str | None
    amount_paise: int | None
    direction: str | None
    kind: str | None
    merchant: str | None
    category: str | None
    review: bool
    parser: str | None
    llm_calls: tuple[LlmCall, ...]


@dataclass(frozen=True)
class ParserRow:
    count: int = 0
    parse_ok: int = 0
    kind_ok: int = 0
    reviewed: int = 0


@dataclass
class Report:
    messages: int
    payments: int
    filter_precision: Ratio
    filter_recall: Ratio
    parse: Ratio
    kind: Ratio
    category_auto: Ratio
    category_coverage: Ratio
    review_rate: Ratio
    review_agreement: Ratio
    silent_errors: list[str]
    unnecessary_reviews: list[str]
    missed_reviews: list[str]
    llm_calls: int
    outcomes: Counter
    input_tokens: int
    output_tokens: int
    cost_usd_micros: int
    cost_per_message_micros: float
    avg_ok_latency_ms: float | None
    by_parser: dict[str, ParserRow]
    filter_misses: list[str] = field(default_factory=list)
    parse_misses: list[str] = field(default_factory=list)
    kind_misses: list[str] = field(default_factory=list)
    category_misses: list[str] = field(default_factory=list)


def _parse_ok(expected: dict, observed: Observed) -> bool:
    return (
        observed.amount_paise is not None
        and abs(observed.amount_paise) == expected["amount_paise"]
        and observed.direction == expected["direction"]
        and observed.merchant == expected["merchant"]
    )


def score(pairs: list[tuple[dict, Observed]]) -> Report:
    """Payment is the positive class for the filter; every other metric is over payments that got through."""
    payments = [p for p in pairs if p[0]["filtered"] is None]
    kept = [p for p in pairs if p[1].filtered is None]
    through = [p for p in payments if p[1].filtered is None]

    with_category = [(e, o) for e, o in through if e["category"]]
    auto = [(e, o) for e, o in with_category if o.category and not o.review]
    # Confirmed without asking, but wrong: the outcome "never silently guess" is about.
    silent = [e["id"] for e, o in through if not o.review and o.category and o.category != e["category"]]

    calls = [c for _, o in pairs for c in o.llm_calls]
    ok_latency = [c.latency_ms for c in calls if c.outcome == "ok"]
    cost = sum(c.cost_usd_micros or 0 for c in calls)

    by_parser: dict[str, ParserRow] = {}
    for e, o in through:
        if o.parser is None:
            continue
        row = by_parser.get(o.parser, ParserRow())
        by_parser[o.parser] = ParserRow(
            row.count + 1,
            row.parse_ok + _parse_ok(e, o),
            row.kind_ok + (o.kind == e["kind"]),
            row.reviewed + o.review,
        )

    return Report(
        messages=len(pairs),
        payments=len(payments),
        filter_precision=Ratio(len(through), len(kept)),
        filter_recall=Ratio(len(through), len(payments)),
        parse=Ratio(sum(_parse_ok(e, o) for e, o in through), len(through)),
        kind=Ratio(sum(o.kind == e["kind"] for e, o in through), len(through)),
        category_auto=Ratio(sum(o.category == e["category"] for e, o in auto), len(auto)),
        category_coverage=Ratio(len(auto), len(with_category)),
        review_rate=Ratio(sum(o.review for _, o in through), len(through)),
        review_agreement=Ratio(sum(o.review == e["review"] for e, o in through), len(through)),
        silent_errors=silent,
        unnecessary_reviews=[e["id"] for e, o in through if o.review and not e["review"]],
        missed_reviews=[e["id"] for e, o in through if e["review"] and not o.review],
        llm_calls=len(calls),
        outcomes=Counter(c.outcome for c in calls),
        input_tokens=sum(c.input_tokens or 0 for c in calls),
        output_tokens=sum(c.output_tokens or 0 for c in calls),
        cost_usd_micros=cost,
        cost_per_message_micros=cost / len(pairs) if pairs else 0.0,
        avg_ok_latency_ms=sum(ok_latency) / len(ok_latency) if ok_latency else None,
        by_parser=by_parser,
        filter_misses=[e["id"] for e, o in pairs if (e["filtered"] is None) != (o.filtered is None)],
        parse_misses=[e["id"] for e, o in through if not _parse_ok(e, o)],
        kind_misses=[e["id"] for e, o in through if o.kind != e["kind"]],
        category_misses=[e["id"] for e, o in auto if o.category != e["category"]],
    )


class Throttled:
    """Spaces categorizer calls so a burst of unknown merchants stays under the provider's rate limit."""

    def __init__(self, categorizer: Categorizer, seconds: float):
        self._categorizer = categorizer
        self._seconds = seconds
        self._last = 0.0

    def __call__(self, merchant: str) -> CategoryResult:
        wait = self._last + self._seconds - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            return self._categorizer(merchant)
        finally:
            self._last = time.monotonic()


def observe(db_path: Path, message_id: int, status: IngestStatus) -> Observed:
    conn = connect(db_path)
    try:
        message = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        if status is IngestStatus.FILTERED:
            return Observed(message["filter_reason"], None, None, None, None, None, False, None, ())
        txn = conn.execute("SELECT * FROM transactions WHERE message_id = ?", (message_id,)).fetchone()
        calls = tuple(
            LlmCall(
                r["model"],
                r["attempt"],
                r["input_tokens"],
                r["output_tokens"],
                r["cost_usd_micros"],
                r["latency_ms"],
                r["outcome"],
            )
            for r in conn.execute("SELECT * FROM llm_calls WHERE message_id = ? ORDER BY id", (message_id,))
        )
    finally:
        conn.close()
    if txn is None:
        return Observed(None, None, None, None, None, None, False, None, calls)
    return Observed(
        None,
        txn["amount_paise"],
        txn["direction"],
        txn["kind"],
        txn["merchant_raw"],
        txn["category"],
        txn["status"] == "needs_review",
        txn["parser"],
        calls,
    )


def run(dataset: Path, settings: Settings, categorizer: Categorizer) -> list[tuple[dict, Observed]]:
    rows = [json.loads(line) for line in dataset.read_text(encoding="utf-8").splitlines() if line.strip()]
    conn = connect(settings.db_path)
    try:
        init_db(conn)
    finally:
        conn.close()
    notifier = LogNotifier()
    pairs = []
    for row in rows:
        conn = connect(settings.db_path)
        try:
            ingested = ingest_sms(conn, row["text"], settings, received_at=utc_now())
        finally:
            conn.close()
        if ingested.status is IngestStatus.RECEIVED:
            process_message(settings.db_path, ingested.message_id, settings, categorizer, notifier)
        pairs.append((row, observe(settings.db_path, ingested.message_id, ingested.status)))
    return pairs


def render(report: Report, *, model: str, run_at: datetime) -> str:
    def ids(values: list[str]) -> str:
        return ", ".join(f"`{v}`" for v in values) or "none"

    latency = f"{report.avg_ok_latency_ms:.0f} ms" if report.avg_ok_latency_ms is not None else "n/a"
    ok = report.outcomes["ok"]
    per_call = f"{report.input_tokens / ok:.0f} in / {report.output_tokens / ok:.0f} out" if ok else "n/a"
    outcomes = ", ".join(f"{k} {v}" for k, v in sorted(report.outcomes.items())) or "none"
    lines = [
        "# Eval results",
        "",
        f"Run {run_at.astimezone(IST):%Y-%m-%d %H:%M} IST, model `{model}`, "
        f"{report.messages} messages ({report.payments} payments). Produced by `python -m eval.run_eval`.",
        "",
        "| Metric | Result |",
        "|---|---|",
        f"| Filter precision (kept messages that are payments) | {report.filter_precision} |",
        f"| Filter recall (payments that were kept) | {report.filter_recall} |",
        f"| Parse accuracy (amount, direction, merchant) | {report.parse} |",
        f"| Kind accuracy (spend, refund, income, transfer, card bill) | {report.kind} |",
        f"| Category accuracy when decided automatically | {report.category_auto} |",
        f"| Category coverage (decided without asking) | {report.category_coverage} |",
        f"| Silent errors (confirmed without asking, wrong) | {len(report.silent_errors)} |",
        f"| Review rate | {report.review_rate} |",
        f"| Review decision matches the label | {report.review_agreement} |",
        f"| LLM calls (outcomes) | {report.llm_calls} ({outcomes}) |",
        f"| Tokens per successful call | {per_call} |",
        f"| Cost | {report.cost_usd_micros} micro-USD total, "
        f"{report.cost_per_message_micros:.1f} per message |",
        f"| Average LLM latency (successful calls) | {latency} |",
        "",
        "## By parser",
        "",
        "| Parser | Payments | Parse ok | Kind ok | Sent to review |",
        "|---|---|---|---|---|",
        *[
            f"| {name} | {row.count} | {row.parse_ok} | {row.kind_ok} | {row.reviewed} |"
            for name, row in report.by_parser.items()
        ],
        "",
        "## Cases to look at",
        "",
        f"- Silent errors: {ids(report.silent_errors)}",
        f"- Unnecessary reviews: {ids(report.unnecessary_reviews)}",
        f"- Missed reviews: {ids(report.missed_reviews)}",
        f"- Filter mistakes: {ids(report.filter_misses)}",
        f"- Parse mistakes: {ids(report.parse_misses)}",
        f"- Kind mistakes: {ids(report.kind_misses)}",
        f"- Category mistakes: {ids(report.category_misses)}",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--no-llm", action="store_true", help="skip Gemini; unknown merchants go to review")
    parser.add_argument("--throttle", type=float, default=THROTTLE_SECONDS, help="seconds between LLM calls")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        # Fixed own names match the synthetic dataset; real ones in .env are not used for the eval.
        settings = Settings(
            webhook_secret=secrets.token_urlsafe(24),
            dedupe_hmac_key=secrets.token_urlsafe(24),
            db_path=Path(tmp) / "eval.db",
            telegram_bot_token=None,
            telegram_chat_id=None,
            own_names=["PRIYA SHARMA"],
            own_vpas=["priya@okicici"],
            account_labels={},
        )
        categorizer: Categorizer = no_llm
        model = "none (--no-llm)"
        gemini = None
        if not args.no_llm:
            if settings.llm_api_key is None:
                parser.error("LLM_API_KEY is not set; use --no-llm or add the key to .env")
            gemini = GeminiCategorizer(
                api_key=settings.llm_api_key.get_secret_value(),
                model=settings.llm_model,
                timeout_seconds=settings.llm_timeout_seconds,
                price_input_usd_per_m=settings.llm_price_input_usd_per_m,
                price_output_usd_per_m=settings.llm_price_output_usd_per_m,
            )
            categorizer, model = Throttled(gemini, args.throttle), settings.llm_model
        try:
            pairs = run(DATASET, settings, categorizer)
        finally:
            if gemini is not None:
                gemini.close()

    text = render(score(pairs), model=model, run_at=datetime.now(UTC))
    print(text)
    RESULTS.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
