import asyncio
import logging
from collections.abc import Awaitable, Callable

from telegram import Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from spendnudge.config import Settings
from spendnudge.notify.base import Notifier
from spendnudge.parsers.chat import parse_chat
from spendnudge.pipeline import Categorizer, IngestResult, IngestStatus, ingest_chat, process_message
from spendnudge.storage.db import connect, format_utc

logger = logging.getLogger(__name__)

HELP_TEXT = "spendnudge is running. Log a cash spend with: spent 250 on chai"
CHAT_HINT = "Try: spent 250 on chai"

Handler = Callable[[Update, ContextTypes.DEFAULT_TYPE], Awaitable[None]]


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(HELP_TEXT)


async def ignore_stranger(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.warning("telegram update from another chat ignored")


def owner_filter(chat_id: int) -> filters.BaseFilter:
    return filters.Chat(chat_id=chat_id)


def chat_entry_handler(settings: Settings, categorizer: Categorizer, notifier: Notifier) -> Handler:
    """Text like 'spent 250 on chai' becomes a chat transaction; the pipeline sends the confirmation."""

    def ingest(text: str, chat_id: int, telegram_message_id: int, received_at: str) -> IngestResult:
        conn = connect(settings.db_path)
        try:
            return ingest_chat(
                conn,
                text,
                settings,
                chat_id=chat_id,
                telegram_message_id=telegram_message_id,
                received_at=received_at,
            )
        finally:
            conn.close()

    async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        # Unparseable text is never stored, so the retry sweep has nothing to retry.
        if parse_chat(message.text) is None:
            await message.reply_text(CHAT_HINT)
            return
        # SQLite and the LLM call are blocking; keep them off the event loop shared with /sms.
        result = await asyncio.to_thread(
            ingest, message.text, update.effective_chat.id, message.message_id, format_utc(message.date)
        )
        if result.status is IngestStatus.RECEIVED:
            await asyncio.to_thread(
                process_message, settings.db_path, result.message_id, settings, categorizer, notifier
            )

    return handle


def build_bot(settings: Settings, categorizer: Categorizer, notifier: Notifier) -> Application:
    """Bot that answers only the owner's chat; updates from any other chat are logged and dropped."""
    # Scheduling is done by our own APScheduler; the library's job queue would be a second scheduler.
    app = ApplicationBuilder().token(settings.telegram_bot_token.get_secret_value()).job_queue(None).build()
    owner = owner_filter(settings.telegram_chat_id)
    app.add_handler(MessageHandler(~owner, ignore_stranger), group=-1)
    app.add_handler(CommandHandler("start", start, filters=owner))
    app.add_handler(
        MessageHandler(
            owner & filters.TEXT & ~filters.COMMAND, chat_entry_handler(settings, categorizer, notifier)
        )
    )
    return app
