"""Welcome message rendering and the welcome reply middleware."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from botcore.middleware.base import Handler, MessageContext
from botcore.models import TelegramBotButton

if TYPE_CHECKING:
    from botcore.models import TelegramBot


# 单独捕获其余花括号，保证遇到非法语法时整段回退。
WELCOME_TOKEN = re.compile(r"\{\{|\}\}|\{[a-z_]+\}|[{}]")


def render_welcome(template: str, user: dict[str, Any], chat: dict[str, Any]) -> str:
    """只展开约定的占位符和双写的花括号，不解释字段访问或格式表达式。"""
    values = {
        "{{": "{",
        "}}": "}",
        "{first_name}": user.get("first_name") or user.get("username") or user.get("id", ""),
        "{last_name}": user.get("last_name", ""),
        "{username}": user.get("username", ""),
        "{user_id}": user.get("id", ""),
        "{group_title}": chat.get("title", ""),
        "{group_id}": chat.get("id", ""),
    }
    try:
        return WELCOME_TOKEN.sub(lambda match: str(values[match[0]]), template)
    except KeyError:
        return template


def _available_buttons(bot: TelegramBot, placement: TelegramBotButton.Placement) -> Iterator[TelegramBotButton]:
    buttons = bot.buttons.filter(enabled=True, placement=placement).order_by("row", "position", "id")
    for button in buttons:
        if button.module == TelegramBotButton.Module.CLONE and not bot.clone_enabled:
            continue
        if button.module == TelegramBotButton.Module.WELCOME and not bot.welcome_enabled:
            continue
        yield button


def build_reply_markup(bot: TelegramBot, *, private_chat: bool = False) -> dict[str, Any] | None:
    """按行构造消息下方的链接与模块按钮。"""
    if not bot.inline_buttons_visible:
        return None
    rows: dict[int, list[dict[str, str]]] = {}
    for button in _available_buttons(bot, TelegramBotButton.Placement.INLINE):
        if not private_chat and button.module in {
            TelegramBotButton.Module.PROFILE, TelegramBotButton.Module.SHOP, TelegramBotButton.Module.RECHARGE,
            TelegramBotButton.Module.BALANCE, TelegramBotButton.Module.ORDERS,
        }:
            continue
        if button.module:
            destination = {"callback_data": f"module:{button.pk}:{button.module}"}
        else:
            destination = {"url": button.url}
        rows.setdefault(button.row, []).append({"text": button.text, **destination})
    if not rows:
        return None
    return {"inline_keyboard": [rows[row] for row in sorted(rows)]}


def _build_keyboard_markup(bot: TelegramBot) -> dict[str, Any] | None:
    if not bot.reply_keyboard_visible:
        return {"remove_keyboard": True}
    rows: dict[int, list[dict[str, str]]] = {}
    for button in _available_buttons(bot, TelegramBotButton.Placement.KEYBOARD):
        rows.setdefault(button.row, []).append({"text": button.text})
    if not rows:
        return None
    return {"keyboard": list(rows.values()), "resize_keyboard": True}


def welcome_middleware(context: MessageContext, next_handler: Handler) -> None:
    """生成欢迎消息，并在私聊中按配置展示或收起底部键盘。"""
    if context.welcome_users:
        chat = context.message.chat
        private_chat = context.message.private_user_id is not None
        reply_markup = build_reply_markup(context.bot, private_chat=private_chat)
        keyboard_markup = _build_keyboard_markup(context.bot) if private_chat else None
        for user in context.welcome_users:
            context.replies.append({
                "chat_id": context.message.chat_id,
                "text": render_welcome(context.bot.welcome_message, user, chat),
                "reply_markup": reply_markup or keyboard_markup,
            })
        if reply_markup is not None and keyboard_markup is not None:
            # Telegram 每条消息只能携带一种键盘。
            context.replies.append({
                "chat_id": context.message.chat_id,
                "text": "请选择下方菜单。" if context.bot.reply_keyboard_visible else "底部键盘已隐藏。",
                "reply_markup": keyboard_markup,
            })
    next_handler(context)
