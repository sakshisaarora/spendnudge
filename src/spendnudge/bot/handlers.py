import logging

from telegram import Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logger = logging.getLogger(__name__)

HELP_TEXT = "spendnudge is running. Log a cash spend with: spent 250 on chai"


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(HELP_TEXT)


async def ignore_stranger(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.warning("telegram update from another chat ignored")


def owner_filter(chat_id: int) -> filters.BaseFilter:
    return filters.Chat(chat_id=chat_id)


def build_bot(token: str, chat_id: int) -> Application:
    """Bot that answers only the owner's chat; updates from any other chat are logged and dropped."""
    # Scheduling is done by our own APScheduler; the library's job queue would be a second scheduler.
    app = ApplicationBuilder().token(token).job_queue(None).build()
    owner = owner_filter(chat_id)
    app.add_handler(MessageHandler(~owner, ignore_stranger), group=-1)
    app.add_handler(CommandHandler("start", start, filters=owner))
    return app
