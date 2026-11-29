import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Button:
    label: str
    data: str


Buttons = Sequence[Sequence[Button]]


class Notifier(Protocol):
    def send(self, text: str, buttons: Buttons = ()) -> bool:
        """Deliver one message to the owner, with optional rows of reply buttons.

        Returns False if it could not be sent; never raises.
        """
        ...


class LogNotifier:
    """Used when Telegram is not configured, so the pipeline runs the same with or without a bot."""

    def send(self, text: str, buttons: Buttons = ()) -> bool:
        logger.info("notification not sent, no channel configured", extra={"fields": {"chars": len(text)}})
        return False
