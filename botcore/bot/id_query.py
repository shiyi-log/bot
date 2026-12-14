"""通过 Telegram 原生选择和转发来源查询 ID，不从正文或显示名推测身份。"""

from __future__ import annotations

from hashlib import blake2s
from typing import TYPE_CHECKING, Any

from botcore.bot.button_copy import with_callback_text
from botcore.bot.button_layout import current_keyboard, keyboard_parent, menu_path
from botcore.bot.transport import MAX_TELEGRAM_IDENTIFIER, is_valid_update_id
from botcore.models import TelegramBot, TelegramBotButton
from botcore.tron.telegram_message import telegram_text_length

if TYPE_CHECKING:
    from botcore.bot.updates import Reply


Module = TelegramBotButton.Module
ID_MODULES = {Module.USER_ID: ("👤", "用户"), Module.GROUP_ID: ("👥", "群组"), Module.CHANNEL_ID: ("📢", "频道")}
SELECTION_FIELDS = ("users_shared", "user_shared", "chat_shared")
SHARE_FIELDS = (*SELECTION_FIELDS, "contact", "forward_origin", "forward_from", "forward_from_chat",
                "forward_sender_name", "forward_date")


def is_id_share(message: dict[str, Any]) -> bool:
    return any(key in message for key in SHARE_FIELDS)


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _notice(chat_id: int, text: str) -> Reply:
    return {"chat_id": chat_id, "text": text, "reply_markup": None}


def _result(chat_id: int, module: str, identifier: Any) -> Reply:
    valid = (is_valid_update_id(identifier) if module == Module.USER_ID
             else type(identifier) is int and -MAX_TELEGRAM_IDENTIFIER <= identifier < 0)
    if not valid:
        return _notice(chat_id, "Telegram 未提供有效的 ID，请使用对应的查询按钮重新选择。")
    icon, label = ID_MODULES[module]
    prefix = f"🔎ID 查询 → [ {label} ]\n\n{icon}{label} ID：\n"
    reply = _notice(chat_id, f"{prefix}{identifier}")
    reply["entities"] = [{"type": "code", "offset": telegram_text_length(prefix), "length": len(str(identifier))}]
    return reply


def _request_id(button: TelegramBotButton, user_id: int) -> int:
    # chat_shared 不含会话类型，用原按钮匹配类型。这个编号仅关联选择器，不授予任何权限。
    binding = f"{button.bot_id}:{button.pk}:{button.placement}:{button.module}:{user_id}"
    if button.parent_id:
        binding += f":{button.parent_id}"
    return int.from_bytes(blake2s(binding.encode(), digest_size=4).digest(), "big", signed=True)


def id_button_reply(button: TelegramBotButton, user_id: int, chat: dict[str, Any]) -> Reply:
    chat_id = chat["id"]
    module = button.module
    if chat["type"] != "private":
        if module == Module.CHANNEL_ID:
            return _notice(chat_id, "请在机器人私聊中选择频道，或转发带来源的频道消息。")
        return with_callback_text(button, _result(chat_id, module, user_id if module == Module.USER_ID else chat_id))
    if user_id != chat_id:
        return _notice(chat_id, "请在自己的私聊中查询 ID。")

    icon, label = ID_MODULES[module]
    selector: dict[str, Any] = {"text": f"{icon}选择{label}"}
    request_id = _request_id(button, user_id)
    if module == Module.USER_ID:
        selector["request_users"] = {"request_id": request_id, "max_quantity": 1}
        reply = _result(chat_id, module, user_id)
        reply["text"] += "\n\n点击下方「选择用户」可查询其他用户的 ID。"
    else:
        selector["request_chat"] = {"request_id": request_id, "chat_is_channel": module == Module.CHANNEL_ID}
        reply = _notice(chat_id, f"🔎ID 查询 → [ {label} ]\n\n请点击下方「选择{label}」，确认分享后即可查看 ID。")
    parent_id, markup = current_keyboard(button.bot, keyboard_parent(button.bot, chat_id))
    if parent_id:
        reply["keyboard_parent_id"] = parent_id
    keyboard = markup or {"keyboard": [], "resize_keyboard": True}
    keyboard["keyboard"].insert(0, [selector])
    keyboard["one_time_keyboard"] = True
    reply["reply_markup"] = keyboard
    return with_callback_text(button, reply)


def _selection(bot: TelegramBot, chat_id: int, field: str, data: dict[str, Any]) -> Reply:
    request_id = data.get("request_id")
    modules = (Module.GROUP_ID, Module.CHANNEL_ID) if field == "chat_shared" else (Module.USER_ID,)
    placements = []
    if bot.enabled and bot.inline_buttons_visible:
        placements.append(TelegramBotButton.Placement.INLINE)
    if bot.enabled and bot.reply_keyboard_visible:
        placements.append(TelegramBotButton.Placement.KEYBOARD)
    buttons = bot.buttons.filter(enabled=True, placement__in=placements, module__in=modules)
    matches = [button for button in buttons if _request_id(button, chat_id) == request_id]
    if type(request_id) is not int or len(matches) != 1 or (
        menu_path(bot, matches[0].parent_id, private_chat=True) is None
    ):
        return _notice(chat_id, "选择已失效，请重新点击查询按钮。")
    if field == "users_shared":
        users = data.get("users")
        data = _object(users[0]) if isinstance(users, list) and len(users) == 1 else {}
    identifier = data.get("chat_id" if field == "chat_shared" else "user_id")
    return _result(chat_id, matches[0].module, identifier)


def _chat_source(chat_id: int, source: dict[str, Any]) -> Reply:
    if source.get("type") in ("group", "supergroup"):
        return _result(chat_id, Module.GROUP_ID, source.get("id"))
    if source.get("type") == "channel":
        return _result(chat_id, Module.CHANNEL_ID, source.get("id"))
    return _notice(chat_id, "Telegram 未提供来源类型，请使用群组或频道查询按钮。")


def shared_id_reply(bot: TelegramBot, chat_id: int, message: dict[str, Any]) -> Reply:
    """只读取 Telegram 提供的来源。隐藏来源时不可退回转发者或联系人信息。"""
    for field in SELECTION_FIELDS:
        if field in message:
            # 轮询中的实例可能早于后台刚保存的显隐设置，校验和恢复键盘使用同一份当前配置。
            bot = TelegramBot.objects.get(pk=bot.pk)
            reply = _selection(bot, chat_id, field, _object(message[field]))
            parent_id, keyboard = current_keyboard(bot, keyboard_parent(bot, chat_id)) if bot.enabled else (None, None)
            if parent_id:
                reply["keyboard_parent_id"] = parent_id
            reply["reply_markup"] = keyboard or {"remove_keyboard": True}
            return reply

    if "forward_origin" in message:
        origin = _object(message["forward_origin"])
        kind = origin.get("type")
        if kind == "user":
            return _result(chat_id, Module.USER_ID, _object(origin.get("sender_user")).get("id"))
        if kind == "channel":
            return _result(chat_id, Module.CHANNEL_ID, _object(origin.get("chat")).get("id"))
        if kind == "chat":
            return _chat_source(chat_id, _object(origin.get("sender_chat")))
    elif "forward_from_chat" in message:
        return _chat_source(chat_id, _object(message["forward_from_chat"]))
    elif "forward_from" in message:
        return _result(chat_id, Module.USER_ID, _object(message["forward_from"]).get("id"))
    elif "contact" in message and "forward_sender_name" not in message and "forward_date" not in message:
        return _result(chat_id, Module.USER_ID, _object(message["contact"]).get("user_id"))
    return _notice(chat_id, "原消息来源已隐藏或不可用，无法查询 ID。请使用对应的查询按钮选择。")
