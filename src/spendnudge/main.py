import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from spendnudge.config import Settings
from spendnudge.storage.db import connect, init_db

logger = logging.getLogger("spendnudge")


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


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        conn = connect(settings.db_path)
        try:
            init_db(conn)
        finally:
            conn.close()
        logger.info("started", extra={"fields": {"db_path": str(settings.db_path)}})
        yield

    app = FastAPI(title="spendnudge", lifespan=lifespan)
    app.state.settings = settings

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

    return app


def run() -> FastAPI:
    configure_logging()
    return create_app()
