"""Welcome message rendering and the welcome reply middleware."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from botcore.middleware.base import Handler, MessageContext
from botcore.models import TelegramBotButton, TelegramBotUser

if TYPE_CHECKING:
    from botcore.bot.updates import Reply
    from botcore.models import TelegramBot, TelegramUpdateReceipt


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
            TelegramBotButton.Module.NOTIFICATIONS,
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


def build_keyboard_markup(bot: TelegramBot) -> dict[str, Any] | None:
    if not bot.reply_keyboard_visible:
        # 下方统一比对布局，兼容升级前可能已下发但没有投递摘要的键盘。
        return None
    rows: dict[int, list[dict[str, str]]] = {}
    for button in _available_buttons(bot, TelegramBotButton.Placement.KEYBOARD):
        rows.setdefault(button.row, []).append({"text": button.text})
    if not rows:
        return None
    return {"keyboard": list(rows.values()), "resize_keyboard": True}


def build_welcome_markup(bot: TelegramBot, *, private_chat: bool) -> dict[str, Any] | None:
    """私聊优先展示底部键盘，无可用按键时兼容原有消息按钮。"""
    if private_chat:
        keyboard = build_keyboard_markup(bot)
        if keyboard is not None:
            return keyboard
    return build_reply_markup(bot, private_chat=private_chat)


def _keyboard_digest(telegram_bot_id: int, markup: dict[str, Any] | None) -> str:
    # 只比较 Telegram 实际显示的布局。链接或回调文案变更由点击时的最新配置处理。
    if not markup or "keyboard" not in markup:
        return ""
    layout = json.dumps([telegram_bot_id, markup], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(layout.encode()).hexdigest()


def confirm_sent_keyboard(receipt: TelegramUpdateReceipt, reply: Reply) -> None:
    """仅在 Telegram 确认发送后记录私聊键盘，拒发或超时保留上一次成功布局。"""
    markup = reply.get("reply_markup")
    if not markup or ("keyboard" not in markup and "remove_keyboard" not in markup) or reply["chat_id"] <= 0:
        return
    digest = _keyboard_digest(receipt.telegram_bot_id, markup)
    TelegramBotUser.objects.filter(
        bot_id=receipt.bot_id, user__telegram_id=reply["chat_id"],
    ).exclude(keyboard_digest=digest).update(keyboard_digest=digest)


def _sync_private_keyboard(context: MessageContext) -> None:
    """借用已有私聊回复更新键盘，保留业务回复的内联菜单。"""
    user_id = context.message.private_user_id
    if user_id is None or context.user is None or not context.replies:
        return
    if context.welcome_users:
        reply = context.replies[-1]
        markup = reply["reply_markup"]
        if markup and "keyboard" in markup:
            return
    else:
        if not context.bot.welcome_enabled:
            return
        reply = next((
            item for item in reversed(context.replies)
            if item["chat_id"] == user_id and item["reply_markup"] is None
        ), None)
        if reply is None:
            return
        markup = build_keyboard_markup(context.bot)

    digest = _keyboard_digest(context.telegram_bot_id, markup)
    links = TelegramBotUser.objects.filter(bot=context.bot, user=context.user)
    if links.exclude(keyboard_digest=digest).exists():
        # 隐藏或删除最后一键时先收起用户已有的键盘。下次欢迎再恢复消息按钮。
        reply["reply_markup"] = markup if digest else {"remove_keyboard": True}


def welcome_middleware(context: MessageContext, next_handler: Handler) -> None:
    """生成欢迎消息，并在私聊中按配置展示或收起底部键盘。"""
    private_chat = context.message.private_user_id is not None
    # 首次私聊恰好触发欢迎模块时，保留该按钮的自定义欢迎语，不再追加默认文案。
    has_keyboard = private_chat and any("keyboard" in (item["reply_markup"] or {}) for item in context.replies)
    if context.welcome_users and not has_keyboard:
        chat = context.message.chat
        reply_markup = build_welcome_markup(context.bot, private_chat=private_chat)
        for user in context.welcome_users:
            context.replies.append({
                "chat_id": context.message.chat_id,
                "text": render_welcome(context.bot.welcome_message, user, chat),
                "reply_markup": reply_markup,
            })
    _sync_private_keyboard(context)
    next_handler(context)
