"""Middleware for Telegram updates and reply planning.

This package provides a lightweight pipeline for generating replies to
Telegram messages.  Each *reply middleware* receives a :class:`MessageContext`
and a ``next_handler`` callable.  It may append entries to
``context.replies``, mutate ``context.welcome_users``, and call
``next_handler(context)`` to continue the chain. Use
``plan_message_replies(context)`` to run the default reply pipeline.
"""

from botcore.middleware.base import MessageContext, ReplyMiddleware, build_reply_pipeline
from botcore.middleware.commands import command_registry, dispatch_middleware
from botcore.middleware.private_support import private_support_middleware
from botcore.middleware.welcome import welcome_middleware

DEFAULT_REPLY_MIDDLEWARES: list[ReplyMiddleware] = [
    private_support_middleware,
    dispatch_middleware,
    welcome_middleware,
]

plan_message_replies = build_reply_pipeline(DEFAULT_REPLY_MIDDLEWARES)

__all__ = [
    "DEFAULT_REPLY_MIDDLEWARES",
    "MessageContext",
    "ReplyMiddleware",
    "build_reply_pipeline",
    "command_registry",
    "dispatch_middleware",
    "plan_message_replies",
    "private_support_middleware",
    "welcome_middleware",
]
