"""Core types for the reply-planning middleware pipeline."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class MessageContext:
    """Carries a parsed Telegram message through the reply-planning pipeline.

    Attributes:
        message: The parsed ``MessageUpdate`` from ``botcore.services.telegram``.
        bot: The ``TelegramBot`` instance this message was received on.
        welcome_users: Telegram user dicts that should receive a welcome reply.
            Populated by ``botcore.services.telegram._capture_message`` before
            the pipeline runs; the ``/start`` handler prepends the sender.
        replies: Accumulated reply dicts.  Each entry matches the ``Reply``
            TypedDict (keys: ``chat_id``, ``text``, ``reply_markup``).
    """

    message: Any  # services.telegram.MessageUpdate at runtime
    bot: Any      # models.TelegramBot at runtime
    welcome_users: list[dict[str, Any]] = field(default_factory=list)
    replies: list[dict[str, Any]] = field(default_factory=list)


Handler = Callable[[MessageContext], None]


class ReplyMiddleware(Protocol):
    """Protocol for a single layer in the reply-planning pipeline.

    A middleware calls ``next_handler(context)`` to continue the chain.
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
