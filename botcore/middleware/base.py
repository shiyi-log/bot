"""Core types for the reply-planning middleware pipeline."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from botcore.bot.updates import MessageUpdate, Reply
    from botcore.models import TelegramBot, TelegramUser


@dataclass
class MessageContext:
    """Carries a parsed Telegram message through the reply-planning pipeline.

    Attributes:
        message: The parsed ``MessageUpdate`` from the Bot update handler.
        bot: The ``TelegramBot`` instance this message was received on.
        welcome_users: Telegram user dicts that should receive a welcome reply.
            Populated by ``botcore.bot.updates._capture_message`` before
            the pipeline runs; the ``/start`` handler prepends the sender.
        replies: Accumulated reply dicts.  Each entry matches the ``Reply``
            TypedDict (keys: ``chat_id``, ``text``, ``reply_markup``).
    """

    message: MessageUpdate
    bot: TelegramBot
    welcome_users: list[dict[str, Any]] = field(default_factory=list)
    replies: list[Reply] = field(default_factory=list)
    # 由接收更新的传输提供。独立调用没有已确认的机器人身份时使用 0。
    telegram_bot_id: int = 0
    # 持久化的更新和用户用于同一回执事务内创建业务任务。
    receipt_id: int | None = None
    user: TelegramUser | None = None


Handler = Callable[[MessageContext], None]


class ReplyMiddleware(Protocol):
    """Protocol for a single layer in the reply-planning pipeline.

    A middleware can call ``next_handler(context)`` to continue the chain.
    It may inspect or modify ``context.replies`` and ``context.welcome_users``
    before or after the call.
    """

    def __call__(self, context: MessageContext, next_handler: Handler) -> None: ...


def _noop(context: MessageContext) -> None:
    return None


def _wrap(layer: ReplyMiddleware, next_handler: Handler) -> Handler:
    def handler(ctx: MessageContext) -> None:
        layer(ctx, next_handler)
    return handler


def build_reply_pipeline(
    middlewares: Sequence[ReplyMiddleware],
    *,
    final: Handler = _noop,
) -> Handler:
    """Compose *middlewares* into a single handler.

    The first middleware in the sequence is the outermost wrapper; it receives
    control first and can inspect replies appended by later middlewares on the
    way back up.

    Args:
        middlewares: Ordered middleware layers, outermost first.
        final: Optional terminal handler called after all middlewares.

    Returns:
        A callable ``(context: MessageContext) -> None``.
    """
    handler: Handler = final
    for layer in reversed(list(middlewares)):
        handler = _wrap(layer, handler)
    return handler
