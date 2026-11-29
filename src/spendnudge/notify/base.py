import logging
from typing import Protocol

logger = logging.getLogger(__name__)


class Notifier(Protocol):
    def send(self, text: str) -> bool:
        """Deliver one message to the owner. Returns False if it could not be sent; never raises."""
        ...


class LogNotifier:
    """Used when Telegram is not configured, so the pipeline runs the same with or without a bot."""

    def send(self, text: str) -> bool:
        logger.info("notification not sent, no channel configured", extra={"fields": {"chars": len(text)}})
        return False
