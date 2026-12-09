"""Welcome message rendering and the welcome reply middleware."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from botcore.middleware.base import Handler, MessageContext
from botcore.models import TelegramBotButton

if TYPE_CHECKING:
    from botcore.models import TelegramBot


def render_welcome(template: str, user: dict[str, Any], chat: dict[str, Any]) -> str:
    """Render *template* with Telegram user and chat fields.

    Supported placeholders: ``{first_name}``, ``{last_name}``, ``{username}``,
    ``{user_id}``, ``{group_title}``, ``{group_id}``.  Unknown or malformed
    placeholders are left as-is.
    """
    values = {
        "first_name": user.get("first_name", "") or user.get("username", "") or str(user.get("id", "")),
        "last_name": user.get("last_name", ""),
        "username": user.get("username", ""),
        "user_id": user.get("id", ""),
        "group_title": chat.get("title", ""),
        "group_id": chat.get("id", ""),
    }
    try:
        return template.format_map(values)
    except (KeyError, ValueError):
        return template


def build_reply_markup(bot: TelegramBot) -> dict[str, Any] | None:
    """按行构造链接与模块按钮，跳过已停用的功能。"""
    rows: dict[int, list[dict[str, str]]] = {}
    buttons = bot.buttons.filter(enabled=True).order_by("row", "position", "id")
    for button in buttons:
        if button.module:
            if button.module == TelegramBotButton.Module.CLONE and not bot.clone_enabled:
                continue
            if button.module == TelegramBotButton.Module.WELCOME and not bot.welcome_enabled:
                continue
            destination = {"callback_data": f"module:{button.pk}:{button.module}"}
        else:
            destination = {"url": button.url}
        rows.setdefault(button.row, []).append({"text": button.text, **destination})
    if not rows:
        return None
    return {"inline_keyboard": [rows[row] for row in sorted(rows)]}


def welcome_middleware(context: MessageContext, next_handler: Handler) -> None:
    """Append a welcome reply for every user in ``context.welcome_users``."""
    if context.welcome_users:
        reply_markup = build_reply_markup(context.bot)
        for user in context.welcome_users:
            context.replies.append({
                "chat_id": context.message.chat_id,
                "text": render_welcome(context.bot.welcome_message, user, context.message.chat),
                "reply_markup": reply_markup,
            })
    next_handler(context)
