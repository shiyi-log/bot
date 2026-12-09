"""Telegram reply-planning middleware.

This package provides a lightweight pipeline for generating replies to
Telegram messages.  Each *reply middleware* receives a :class:`MessageContext`
and a ``next_handler`` callable.  It may append entries to
``context.replies``, mutate ``context.welcome_users``, and must call
``next_handler(context)`` to continue the chain.

Usage::

    from botcore.middleware import DEFAULT_REPLY_MIDDLEWARES, build_reply_pipeline

    pipeline = build_reply_pipeline(DEFAULT_REPLY_MIDDLEWARES)
    pipeline(context)
"""

from botcore.middleware.base import MessageContext, ReplyMiddleware, build_reply_pipeline
from botcore.middleware.commands import command_registry, dispatch_middleware
from botcore.middleware.welcome import welcome_middleware

DEFAULT_REPLY_MIDDLEWARES: list[ReplyMiddleware] = [
    dispatch_middleware,
    welcome_middleware,
]

__all__ = [
    "DEFAULT_REPLY_MIDDLEWARES",
    "MessageContext",
    "ReplyMiddleware",
    "build_reply_pipeline",
    "command_registry",
    "dispatch_middleware",
    "welcome_middleware",
]
