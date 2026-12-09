import time
from collections.abc import Sequence
from functools import partial
from typing import Any, Protocol

from botcore.middleware.commands import command_registry
from botcore.models import TelegramBot
from botcore.runtime_logging import RuntimeLogValue, elapsed_ms
from botcore.services.telegram import TelegramTransport, UpdateResult


class TelegramUpdateHandler(Protocol):
    def __call__(
        self, update: dict[str, Any], transport: TelegramTransport, /, *, bot: TelegramBot,
    ) -> UpdateResult: ...


class TelegramUpdateMiddleware(Protocol):
    """Call the next handler once on normal pass-through and propagate its failure."""

    def __call__(
        self,
        next_handler: TelegramUpdateHandler,
        update: dict[str, Any],
        transport: TelegramTransport,
        /,
        *,
        bot: TelegramBot,
    ) -> UpdateResult: ...


class RuntimeEventSink(Protocol):
    def __call__(
        self, level: str, event: str, message: str, /, **fields: RuntimeLogValue,
    ) -> None: ...


def compose_update_handler(
    handler: TelegramUpdateHandler, middleware: Sequence[TelegramUpdateMiddleware],
) -> TelegramUpdateHandler:
    """Wrap the handler with the first registered middleware on the outside."""
    for layer in reversed(middleware):
        handler = partial(layer, handler)
    return handler


def log_processed_message(
    next_handler: TelegramUpdateHandler,
    update: dict[str, Any],
    transport: TelegramTransport,
    *,
    bot: TelegramBot,
    emit: RuntimeEventSink,
) -> UpdateResult:
    """Emit the existing INFO event once a recognized message has been processed."""
    started = time.monotonic()
    result = next_handler(update, transport, bot=bot)
    if result.user_id is not None:
        emit(
            "INFO", "bot.message_processed", "已处理 Telegram 消息。", bot_id=bot.id,
            command=result.command if command_registry.get(result.command) is not None else None,
            replies_sent=result.replies_sent, duration_ms=elapsed_ms(started),
        )
    return result
