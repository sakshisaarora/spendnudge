import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from telegram import Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from spendnudge.config import Settings
from spendnudge.domain.ist import IST, TIMESTAMP_FORMAT, ist_day_bounds, ist_month_bounds
from spendnudge.domain.money import format_rupees, to_paise
from spendnudge.domain.templates import NOT_OFFERED, summary_text
from spendnudge.domain.totals import summarize
from spendnudge.notify.base import Notifier
from spendnudge.parsers.chat import parse_chat
from spendnudge.pipeline import (
    Categorizer,
    IngestResult,
    IngestStatus,
    ReviewAnswer,
    answer_review,
    deliver_alerts,
    ingest_chat,
    notify_transaction,
    parse_review_callback,
    process_message,
)
from spendnudge.storage import repository as repo
from spendnudge.storage.db import connect, format_utc, utc_now

logger = logging.getLogger(__name__)

HELP_TEXT = (
    "spendnudge is running. Log a cash spend with: spent 250 on chai\n"
    "/today  /month  /review  /budget 15000  /roast on|off"
)
CHAT_HINT = "Try: spent 250 on chai"
NOTHING_TO_REVIEW = "Nothing to review."
BUDGET_HINT = "No budget set. Try: /budget 15000"
ROAST_HINT = "Try: /roast on or /roast off"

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


def review_answer_handler(settings: Settings, notifier: Notifier) -> Handler:
    """A review button tap: apply it once, replace the question with the answer, then send any alerts
    the answer released."""

    def apply(transaction_id: int, choice: str) -> ReviewAnswer:
        conn = connect(settings.db_path)
        try:
            return answer_review(conn, transaction_id, choice, settings)
        finally:
            conn.close()

    def deliver(alert_ids: list[int]) -> None:
        conn = connect(settings.db_path)
        try:
            deliver_alerts(conn, notifier, alert_ids)
        finally:
            conn.close()

    async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        # Callback queries are not covered by the message filter, so check the chat here.
        if update.effective_chat is None or update.effective_chat.id != settings.telegram_chat_id:
            logger.warning("telegram callback from another chat ignored")
            await query.answer()
            return
        decoded = parse_review_callback(query.data or "")
        if decoded is None:
            await query.answer(NOT_OFFERED)
            return
        answer = await asyncio.to_thread(apply, *decoded)
        await query.answer(answer.text if not answer.applied else None)
        if answer.applied:
            await query.edit_message_text(answer.text)
            if answer.alert_ids:
                await asyncio.to_thread(deliver, list(answer.alert_ids))

    return handle


def review_command_handler(settings: Settings, notifier: Notifier) -> Handler:
    """/review re-asks the oldest unanswered payment, for a question lost or scrolled away."""

    def ask() -> bool:
        conn = connect(settings.db_path)
        try:
            txn = repo.oldest_review(conn)
        finally:
            conn.close()
        if txn is None:
            return False
        notify_transaction(notifier, txn)
        return True

    async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await asyncio.to_thread(ask):
            await update.effective_message.reply_text(NOTHING_TO_REVIEW)

    return handle


def summary_handler(settings: Settings, period: str, clock: Callable[[], str] = utc_now) -> Handler:
    """/today (IST day, payment count) or /month (IST month, budget progress)."""

    def build() -> str:
        now = clock()
        start, end = ist_day_bounds(now) if period == "today" else ist_month_bounds(now)
        conn = connect(settings.db_path)
        try:
            summary = summarize(repo.spend_rows(conn, start, end))
            budget = repo.get_settings(conn)["monthly_budget_paise"]
        finally:
            conn.close()
        if period == "today":
            return summary_text("Today", summary, with_budget=False)
        title = datetime.strptime(now, TIMESTAMP_FORMAT).replace(tzinfo=UTC).astimezone(IST).strftime("%B")
        return summary_text(title, summary, budget_paise=budget, with_budget=True)

    async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(await asyncio.to_thread(build))

    return handle


def budget_handler(settings: Settings) -> Handler:
    """/budget shows the monthly budget; /budget 15000 sets it."""

    def run(args: list[str]) -> str:
        conn = connect(settings.db_path)
        try:
            if not args:
                budget = repo.get_settings(conn)["monthly_budget_paise"]
                return f"Monthly budget: {format_rupees(budget)}" if budget else BUDGET_HINT
            try:
                budget = to_paise("".join(args))
            except ValueError:
                return BUDGET_HINT
            with conn:
                repo.set_monthly_budget(conn, budget, utc_now())
        finally:
            conn.close()
        logger.info("budget set")
        return f"Monthly budget set to {format_rupees(budget)}."

    async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(await asyncio.to_thread(run, list(context.args or [])))

    return handle


def roast_handler(settings: Settings) -> Handler:
    """/roast on|off; /roast alone shows the current setting."""

    def run(args: list[str]) -> str:
        choice = " ".join(args).lower()
        conn = connect(settings.db_path)
        try:
            if not choice:
                enabled = bool(repo.get_settings(conn)["roast_mode"])
                return f"Roast mode is {'on' if enabled else 'off'}. {ROAST_HINT}"
            if choice not in ("on", "off"):
                return ROAST_HINT
            with conn:
                repo.set_roast_mode(conn, choice == "on", utc_now())
        finally:
            conn.close()
        return f"Roast mode {choice}."

    async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(await asyncio.to_thread(run, list(context.args or [])))

    return handle


def build_bot(settings: Settings, categorizer: Categorizer, notifier: Notifier) -> Application:
    """Bot that answers only the owner's chat; updates from any other chat are logged and dropped."""
    # Scheduling is done by our own APScheduler; the library's job queue would be a second scheduler.
    app = ApplicationBuilder().token(settings.telegram_bot_token.get_secret_value()).job_queue(None).build()
    owner = owner_filter(settings.telegram_chat_id)
    app.add_handler(MessageHandler(~owner, ignore_stranger), group=-1)
    app.add_handler(CommandHandler("start", start, filters=owner))
    app.add_handler(CommandHandler("review", review_command_handler(settings, notifier), filters=owner))
    app.add_handler(CommandHandler("today", summary_handler(settings, "today"), filters=owner))
    app.add_handler(CommandHandler("month", summary_handler(settings, "month"), filters=owner))
    app.add_handler(CommandHandler("budget", budget_handler(settings), filters=owner))
    app.add_handler(CommandHandler("roast", roast_handler(settings), filters=owner))
    app.add_handler(CallbackQueryHandler(review_answer_handler(settings, notifier)))
    app.add_handler(
        MessageHandler(
            owner & filters.TEXT & ~filters.COMMAND, chat_entry_handler(settings, categorizer, notifier)
        )
    )
    return app
