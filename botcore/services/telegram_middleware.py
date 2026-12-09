import time
from collections.abc import Sequence
from functools import partial
from typing import Any, Protocol

from botcore.models import TelegramBot
from botcore.runtime_logging import RuntimeLogValue, elapsed_ms
from botcore.services.telegram import SUPPORTED_COMMANDS, TelegramTransport, UpdateResult


class TelegramUpdateHandler(Protocol):
    def __call__(
        self, update: dict[str, Any], transport: TelegramTransport, /, *, bot: TelegramBot,
    ) -> UpdateResult: ...


class TelegramUpdateMiddleware(Protocol):
    """正常放行时调用一次下游处理器，并继续传播其异常。"""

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
    """按注册顺序包裹处理器，最先注册的中间件位于最外层。"""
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
    """处理完识别到的消息后，记录既有的 INFO 事件。"""
    started = time.monotonic()
    result = next_handler(update, transport, bot=bot)
    if result.user_id is not None:
        emit(
            "INFO", "bot.message_processed", "已处理 Telegram 消息。", bot_id=bot.id,
            command=result.command if result.command in SUPPORTED_COMMANDS else None,
            replies_sent=result.replies_sent, duration_ms=elapsed_ms(started),
        )
    return result
