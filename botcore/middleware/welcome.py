"""Welcome message rendering and the welcome reply middleware."""

from __future__ import annotations

import hashlib
import json
import re
from typing import TYPE_CHECKING, Any

from botcore.bot.button_layout import build_keyboard_markup, build_reply_markup, current_keyboard
from botcore.bot.id_query import is_id_share
from botcore.middleware.base import Handler, MessageContext
from botcore.models import TelegramBotUser, TelegramUser
from botcore.modules import module_enabled

if TYPE_CHECKING:
    from botcore.bot.updates import Reply
    from botcore.models import TelegramBot


# 单独捕获其余花括号，保证遇到非法语法时整段回退。
WELCOME_TOKEN = re.compile(r"\{\{|\}\}|\{[a-z_]+\}|[{}]")


def welcome_enabled(bot: TelegramBot) -> bool:
    """欢迎文案同时遵守单机设置与当前模块快照，菜单导航独立保留。"""
    return bot.welcome_enabled and module_enabled("welcome")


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


def confirm_sent_keyboard(bot_id: int, telegram_bot_id: int, reply: Reply) -> None:
    """仅在 Telegram 确认发送后记录私聊键盘，拒发或超时保留上一次成功布局。"""
    markup = reply.get("reply_markup")
    if not markup or ("keyboard" not in markup and "remove_keyboard" not in markup) or reply["chat_id"] <= 0:
        return
    digest = _keyboard_digest(telegram_bot_id, markup)
    parent_id = reply.get("keyboard_parent_id") if digest else None
    links = TelegramBotUser.objects.filter(bot_id=bot_id, user__telegram_id=reply["chat_id"])
    if parent_id and not links.exists():
        # 用户可能先点击历史消息，尚无本地私聊关系。回调不增加发言数。
        user, _ = TelegramUser.objects.get_or_create(telegram_id=reply["chat_id"])
        TelegramBotUser.objects.get_or_create(bot_id=bot_id, user=user)
    state = {"keyboard_digest": digest, "keyboard_parent_id": parent_id}
    links.exclude(**state).update(**state)


def _sync_private_keyboard(context: MessageContext) -> None:
    """借用已有回复热更新当前层级，明确的切换菜单或内联操作优先。"""
    user_id = context.message.private_user_id
    if user_id is None or context.user is None or not context.replies:
        return
    if any(
        item["chat_id"] == user_id and ({"keyboard", "remove_keyboard"} & (item.get("reply_markup") or {}).keys())
        for item in context.replies
    ):
        return
    if context.welcome_users:
        reply = context.replies[-1]
    else:
        # 分享或转发只返回查询结果，选择器的键盘由查询流程自行恢复。
        if is_id_share(context.message.message):
            return
        reply = next((
            item for item in reversed(context.replies)
            if item["chat_id"] == user_id and item["reply_markup"] is None
        ), None)
        if reply is None:
            return
    link = TelegramBotUser.objects.filter(bot=context.bot, user=context.user).values(
        "keyboard_digest", "keyboard_parent_id",
    ).first()
    if not link:
        return
    previous = link["keyboard_parent_id"]
    if context.welcome_users:
        parent_id, markup = None, reply["reply_markup"]
    else:
        parent_id, markup = current_keyboard(context.bot, previous)
    digest = _keyboard_digest(context.telegram_bot_id, markup)
    if link["keyboard_digest"] == digest and previous == parent_id:
        return
    if markup and "inline_keyboard" in markup and (previous or not welcome_enabled(context.bot)):
        # 从子键盘返回或只剩导航时，收起旧键盘不能覆盖首页入口。
        context.replies.append({"chat_id": user_id, "text": "已返回主菜单。", "reply_markup": {"remove_keyboard": True}})
        return
    reply["reply_markup"] = markup if digest else {"remove_keyboard": True}
    if parent_id:
        reply["keyboard_parent_id"] = parent_id


def welcome_middleware(context: MessageContext, next_handler: Handler) -> None:
    """生成欢迎消息，并在私聊中按配置展示或收起底部键盘。"""
    private_chat = context.message.private_user_id is not None
    # 首次私聊恰好触发欢迎模块时，保留该按钮的自定义欢迎语，不再追加默认文案。
    has_keyboard = private_chat and any("keyboard" in (item["reply_markup"] or {}) for item in context.replies)
    if context.welcome_users and not has_keyboard:
        chat = context.message.chat
        reply_markup = build_welcome_markup(context.bot, private_chat=private_chat)
        if welcome_enabled(context.bot):
            for user in context.welcome_users:
                context.replies.append({
                    "chat_id": context.message.chat_id,
                    "text": render_welcome(context.bot.welcome_message, user, chat),
                    "reply_markup": reply_markup,
                })
        elif context.message.command == "/start" and (private_chat or reply_markup):
            context.replies.append({
                "chat_id": context.message.chat_id,
                "text": "主菜单" if reply_markup else "当前暂无可用按钮。",
                "reply_markup": reply_markup,
            })
    _sync_private_keyboard(context)
    next_handler(context)
