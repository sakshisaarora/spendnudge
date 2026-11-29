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

from spendnudge.config import Settings
from spendnudge.jobs.retry_sweep import sweep_messages
from spendnudge.llm.client import GeminiCategorizer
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


def create_app(settings: Settings | None = None, categorizer: Categorizer | None = None) -> FastAPI:
    settings = settings or Settings()
    categorizer = categorizer or default_categorizer(settings)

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
            sweep_messages, "interval", minutes=1, args=[settings, categorizer], id="retry_sweep"
        )
        scheduler.start()
        app.state.scheduler = scheduler
        logger.info("started", extra={"fields": {"db_path": str(settings.db_path)}})
        try:
            yield
        finally:
            scheduler.shutdown(wait=False)
            if isinstance(categorizer, GeminiCategorizer):
                categorizer.close()

    app = FastAPI(title="spendnudge", lifespan=lifespan)
    app.state.settings = settings
    app.state.categorizer = categorizer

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
                process_message, settings.db_path, result.message_id, settings, categorizer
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
