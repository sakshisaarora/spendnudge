import hmac
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from telegram.error import TelegramError
from telegram.ext import Application

from spendnudge.bot.handlers import build_bot
from spendnudge.config import Settings
from spendnudge.jobs.daily_report import MISFIRE_GRACE_SECONDS, report_time_utc, send_daily_report
from spendnudge.jobs.retry_sweep import resend_alerts, sweep_messages
from spendnudge.llm.client import GeminiCategorizer
from spendnudge.notify.base import LogNotifier, Notifier
from spendnudge.notify.telegram import TelegramNotifier
from spendnudge.pipeline import Categorizer, IngestResult, IngestStatus, ingest_sms, no_llm, process_message
from spendnudge.storage.db import connect, init_db, utc_now

logger = logging.getLogger("spendnudge")

MAX_SMS_BYTES = 2048


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        entry.update(getattr(record, "fields", {}))
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry)


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    # httpx logs every request URL at INFO, and Telegram URLs contain the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)


def default_categorizer(settings: Settings) -> Categorizer:
    if settings.llm_api_key is None:
        return no_llm
    return GeminiCategorizer(
        api_key=settings.llm_api_key.get_secret_value(),
        model=settings.llm_model,
        timeout_seconds=settings.llm_timeout_seconds,
        price_input_usd_per_m=settings.llm_price_input_usd_per_m,
        price_output_usd_per_m=settings.llm_price_output_usd_per_m,
    )


def telegram_configured(settings: Settings) -> bool:
    return settings.telegram_bot_token is not None and settings.telegram_chat_id is not None


def default_notifier(settings: Settings) -> Notifier:
    if not telegram_configured(settings):
        return LogNotifier()
    return TelegramNotifier(
        token=settings.telegram_bot_token.get_secret_value(), chat_id=settings.telegram_chat_id
    )


async def start_bot(settings: Settings, categorizer: Categorizer, notifier: Notifier) -> Application | None:
    """Best effort: Telegram being unreachable at startup must not stop /sms from accepting payments."""
    bot = build_bot(settings, categorizer, notifier)
    try:
        await bot.initialize()
        await bot.start()
        await bot.updater.start_polling(allowed_updates=["message", "callback_query"])
    except TelegramError as exc:
        logger.warning("telegram bot not started", extra={"fields": {"error": type(exc).__name__}})
        if bot.running:
            await bot.stop()
        await bot.shutdown()
        return None
    return bot


def create_app(
    settings: Settings | None = None,
    categorizer: Categorizer | None = None,
    notifier: Notifier | None = None,
) -> FastAPI:
    settings = settings or Settings()
    categorizer = categorizer or default_categorizer(settings)
    notifier = notifier or default_notifier(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        conn = connect(settings.db_path)
        try:
            init_db(conn)
        finally:
            conn.close()
        # One worker and no overlap: a slow sweep is skipped rather than run twice in parallel.
        scheduler = BackgroundScheduler(timezone=UTC, job_defaults={"max_instances": 1, "coalesce": True})
        scheduler.add_job(
            sweep_messages, "interval", minutes=1, args=[settings, categorizer, notifier], id="retry_sweep"
        )
        scheduler.add_job(resend_alerts, "interval", minutes=1, args=[settings, notifier], id="alert_resend")
        report_hour, report_minute = report_time_utc(settings.daily_report_hour)
        scheduler.add_job(
            send_daily_report,
            "cron",
            hour=report_hour,
            minute=report_minute,
            args=[settings, notifier],
            id="daily_report",
            misfire_grace_time=MISFIRE_GRACE_SECONDS,
        )
        scheduler.start()
        app.state.scheduler = scheduler
        bot = await start_bot(settings, categorizer, notifier) if telegram_configured(settings) else None
        fields = {"db_path": str(settings.db_path), "bot": bot is not None}
        logger.info("started", extra={"fields": fields})
        try:
            yield
        finally:
            if bot is not None:
                await bot.updater.stop()
                await bot.stop()
                await bot.shutdown()
            scheduler.shutdown(wait=False)
            if isinstance(categorizer, GeminiCategorizer):
                categorizer.close()
            if isinstance(notifier, TelegramNotifier):
                notifier.close()

    app = FastAPI(title="spendnudge", lifespan=lifespan)
    app.state.settings = settings
    app.state.categorizer = categorizer
    app.state.notifier = notifier

    @app.get("/health")
    def health() -> JSONResponse:
        try:
            conn = connect(settings.db_path)
            try:
                conn.execute("SELECT 1 FROM settings WHERE id = 1").fetchone()
            finally:
                conn.close()
        except Exception:
            logger.exception("health check failed")
            return JSONResponse({"status": "error", "db": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ok", "db": "ok"})

    @app.post("/sms")
    async def receive_sms(request: Request, background_tasks: BackgroundTasks) -> JSONResponse:
        supplied = request.headers.get("x-webhook-secret", "")
        expected = settings.webhook_secret.get_secret_value()
        if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
            logger.warning("sms rejected", extra={"fields": {"reason": "bad_secret"}})
            return JSONResponse({"error": "unauthorized"}, status_code=401)

        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_SMS_BYTES:
            return JSONResponse({"error": "too_large"}, status_code=413)
        body = await request.body()
        if len(body) > MAX_SMS_BYTES:
            return JSONResponse({"error": "too_large"}, status_code=413)
        try:
            text = body.decode("utf-8").strip()
        except UnicodeDecodeError:
            return JSONResponse({"error": "not_utf8"}, status_code=400)
        if not text:
            return JSONResponse({"error": "empty"}, status_code=400)

        result = await run_in_threadpool(_ingest, text)
        if result.status is IngestStatus.RECEIVED:
            background_tasks.add_task(
                process_message, settings.db_path, result.message_id, settings, categorizer, notifier
            )
        status_code = 200 if result.status is IngestStatus.DUPLICATE else 202
        return JSONResponse({"status": result.status.value, "message_id": result.message_id}, status_code)

    def _ingest(text: str) -> IngestResult:
        conn = connect(settings.db_path)
        try:
            return ingest_sms(conn, text, settings, received_at=utc_now())
        finally:
            conn.close()

    return app


def run() -> FastAPI:
    configure_logging()
    return create_app()
