"""把后台配置的子按钮接到模块入口，返回时只展示菜单。"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from botcore.bot.button_copy import with_callback_text
from botcore.bot.button_layout import (
    build_keyboard_markup, build_reply_markup, button_visible, keyboard_parent, menu_path,
)
from botcore.bot.recharge_drafts import recharge_drafts
from botcore.bot.transport import is_valid_update_id
from botcore.middleware.welcome import build_welcome_markup, render_welcome
from botcore.models import TelegramBot, TelegramBotButton, TelegramUser, TronSubscriptionDraft
from botcore.modules import module_enabled

if TYPE_CHECKING:
    from botcore.bot.updates import Reply


def _attach_keyboard(
    replies: list[Reply], markup: dict[str, Any], parent_id: int | None, prompt: str,
) -> None:
    reply = replies[-1]
    current = reply["reply_markup"]
    if current and "keyboard" in current and current.get("one_time_keyboard") and "keyboard" in markup:
        # ID 选择器只占第一行，下面仍显示新进入的子键盘。
        markup["keyboard"].insert(0, current["keyboard"][0])
        markup["one_time_keyboard"] = True
    elif current and "inline_keyboard" in current:
        # Telegram 一条消息只能使用一种键盘。保留业务按钮并单独下发底部键盘。
        reply = {"chat_id": reply["chat_id"], "text": prompt, "reply_markup": None}
        replies.append(reply)
    reply["reply_markup"] = markup
    if parent_id:
        reply["keyboard_parent_id"] = parent_id
    else:
        reply.pop("keyboard_parent_id", None)


def attach_children(
    button: TelegramBotButton, replies: list[Reply], *, private_chat: bool,
) -> list[Reply]:
    """仅在打开或返回入口时附加子按钮，后续操作、确认和回执重放不触发导航。"""
    bot = button.bot
    if not button_visible(bot, button, private_chat):
        return replies
    inline = build_reply_markup(bot, private_chat=private_chat, parent_id=button.pk)
    keyboard = build_keyboard_markup(bot, parent_id=button.pk) if private_chat else None
    if button.module in {TelegramBotButton.Module.MENU, TelegramBotButton.Module.PRESET}:
        reply = replies[-1]
        if button.module == TelegramBotButton.Module.PRESET and button.url:
            # 入口保留回调，链接放在回复里，和子菜单一起展示。
            reply["reply_markup"] = {"inline_keyboard": [[{"text": "打开链接", "url": button.url}]]}
        elif button.module == TelegramBotButton.Module.MENU and not inline and not keyboard:
            reply["text"] = "当前菜单暂无可用按钮。"
        replies[-1] = with_callback_text(button, reply)
    if not inline and not keyboard:
        return replies
    reply = replies[-1]
    if button.module == TelegramBotButton.Module.WELCOME:
        # 欢迎模块本身有子项时，展示子菜单而非一级布局。
        reply["reply_markup"] = None
    if keyboard and (reply["reply_markup"] or {}).get("one_time_keyboard"):
        # 混合布局只发一次选择器键盘，另发消息按钮。
        _attach_keyboard(replies, keyboard, button.pk, button.text)
        keyboard = None
    if inline:
        current = reply["reply_markup"]
        if current and "inline_keyboard" in current:
            current["inline_keyboard"].extend(inline["inline_keyboard"])
        elif current:
            replies.append({
                "chat_id": reply["chat_id"], "text": f"请选择「{button.text}」下的功能。", "reply_markup": inline,
            })
        else:
            reply["reply_markup"] = inline
    if keyboard:
        _attach_keyboard(replies, keyboard, button.pk, f"已打开「{button.text}」键盘。")
    return replies


def go_back(
    bot: TelegramBot, current_id: int, sender: dict[str, Any], chat: dict[str, Any], telegram_bot_id: int,
    render_private_menu: Callable[[TelegramBotButton, dict[str, Any], int], list[Reply]],
) -> list[Reply]:
    """按最新父链返回一层，旧键盘失效时回首页，不重复调用上级模块。"""
    chat_id = chat["id"]
    private = chat["type"] == "private" and chat_id == sender["id"]
    path = menu_path(bot, current_id, private_chat=private)
    if path and private and is_valid_update_id(telegram_bot_id):
        TelegramUser.objects.select_for_update().filter(telegram_id=chat_id).exists()
        recharge_drafts(bot.pk, telegram_bot_id, chat_id).delete()
        TronSubscriptionDraft.objects.filter(
            bot_id=bot.pk, telegram_bot_id=telegram_bot_id, telegram_user_id=chat_id,
        ).delete()

    parent = path[1] if path and len(path) > 1 else None
    if parent:
        parent.bot = bot
        if private:
            replies = render_private_menu(parent, sender, telegram_bot_id)
        else:
            replies = [{"chat_id": chat_id, "text": parent.text, "reply_markup": None}]
        attach_children(parent, replies, private_chat=private)
    else:
        replies = [{
            "chat_id": chat_id,
            "text": render_welcome(bot.welcome_message, sender, chat) if module_enabled("welcome") else "主菜单",
            "reply_markup": build_welcome_markup(bot, private_chat=private),
        }]
    if private and not any("keyboard" in (reply["reply_markup"] or {}) for reply in replies):
        # 返回纯消息菜单时恢复最近一层有效底部键盘，避免旧键盘滞留。
        previous = keyboard_parent(bot, chat_id)
        if previous:
            scope = None
            markup = None
            for ancestor in (path or [])[2:]:
                markup = build_keyboard_markup(bot, parent_id=ancestor.pk)
                if markup:
                    scope = ancestor.pk
                    break
            if scope != previous:
                markup = markup or build_keyboard_markup(bot) or {"remove_keyboard": True}
                _attach_keyboard(replies, markup, scope, "已返回上级菜单。")
    return replies
