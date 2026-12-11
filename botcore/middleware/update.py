"""Compose middleware around Telegram update handling."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Sequence
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol

from botcore.bot.button_modules import MONITOR_MENU_ACTIONS, parse_button_callback
from botcore.bot.private_support import parse_support_callback
from botcore.bot.transport import is_valid_update_id
from botcore.bot.tron_subscription_menu import KIND_LABELS, METRICS, STATUS_ACTIONS
from botcore.middleware.commands import command_registry
from botcore.runtime_logging import RuntimeEventSink, elapsed_ms
from botcore.tron.addresses import is_valid_tron_address

if TYPE_CHECKING:
    from botcore.bot.transport import TelegramTransport
    from botcore.bot.updates import UpdateResult
    from botcore.models import TelegramBot


CHAT_LABELS = {"private": "私聊", "group": "群组", "supergroup": "超级群组", "channel": "频道"}
COMMAND_LABELS = {
    "/start": "开始会话", "/id": "查询用户 ID", "/chatid": "查询会话 ID", "/monitor": "查询监听快照",
}
MESSAGE_LABELS = {
    "new_chat_members": "新成员加入", "left_chat_member": "成员离开", "photo": "图片消息", "video": "视频消息",
    "voice": "语音消息", "document": "文件消息", "sticker": "贴纸消息", "audio": "音频消息",
    "animation": "动图消息", "video_note": "圆形视频消息", "contact": "联系人消息", "location": "位置消息",
    "venue": "地点消息", "poll": "投票消息", "dice": "骰子消息", "game": "游戏消息", "story": "动态消息",
    "text": "文字消息",
}
MODULE_LABELS = {"tron_monitor": "地址监听", "welcome": "欢迎消息", "clone": "机器人克隆"}
SUBSCRIPTION_LABELS = {
    "manage": "管理地址", "metrics": "设置监听阈值", "delete": "删除监听", "confirm": "确认删除", "cancel": "取消删除",
}
PUBLIC_USERNAME = re.compile(r"[A-Za-z0-9_]{1,64}")
TOKEN_LIKE = re.compile(r"[0-9]{5,19}\s*:\s*[A-Za-z0-9_-]{20,}")
LABELED_CREDENTIAL = re.compile(
    r"""(?P<label>
        (?<!\w)(?:[a-z0-9]+[_-])*
        (?:api[ _-]?(?:key|hash)|token|password|passwd|secret(?:[ _-]?key)?|private[ _-]?key|
           encryption[ _-]?key|string[ _-]?session|session(?:[ _-]?(?:id|string))?|
           authorization|redis[_-]url|database[_-]url)
        ["']?\s*[:：=]\s*(?:(?:bearer|basic)[ \t]+)?
        | (?:密码|验证码|私钥|密钥|令牌)[ \t]*(?:[:：=]|是)[ \t]*
        | \bbearer[ \t]+
    )(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|[^\s,;，；&]+)""",
    re.IGNORECASE | re.VERBOSE,
)
CREDENTIAL_URI = re.compile(r"(?P<scheme>\b(?:https?|rediss?|postgres(?:ql)?)://)[^/?#@\s]+@", re.IGNORECASE)
KEY_LIKE = re.compile(
    r"(?<![\w-])(?:0x)?[0-9a-f]{64}(?![\w-])|"
    r"(?<![\w-])[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?![\w-])",
    re.IGNORECASE,
)


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _sender_label(sender: dict[str, Any], user_id: int | None, *, as_chat: bool = False) -> str:
    name_fields = ("title",) if as_chat else ("first_name", "last_name")
    name_values = (sender.get(key) for key in name_fields)
    name = " ".join(value for value in name_values if isinstance(value, str))
    name = TOKEN_LIKE.sub("[已隐藏]", " ".join(name.split()))[:128]
    name = name.replace("「", "〔").replace("」", "〕")
    username = sender.get("username")
    details = [f"@{username}"] if isinstance(username, str) and PUBLIC_USERNAME.fullmatch(username) else []
    if not as_chat and is_valid_update_id(user_id) and sender.get("id") == user_id:
        details.append(f"用户 ID {user_id}")
    if not name:
        return "，".join(details) or "身份未提供"
    return f"「{name}」" + (f"（{'，'.join(details)}）" if details else "")


def _describe_callback(update: dict[str, Any]) -> str:
    if parse_support_callback(update) is not None:
        return "点击「回复用户」按钮"
    callback = parse_button_callback(update)
    if callback is None:
        return "点击按钮"
    label = MODULE_LABELS[callback.module]
    if callback.monitor_action is not None:
        label = MONITOR_MENU_ACTIONS[callback.monitor_action][0]
    elif callback.subscription_action is not None:
        action = callback.subscription_action.action
        if action in STATUS_ACTIONS:
            kind, enabled = STATUS_ACTIONS[action]
            label = f"{'恢复' if enabled else '暂停'}{KIND_LABELS[kind]}"
        elif action in METRICS:
            label = f"设置{METRICS[action][0]}阈值"
        else:
            label = SUBSCRIPTION_LABELS.get(action, label)
    elif callback.confirmation is not None:
        label = "确认克隆"
    return f"点击「{label}」按钮"


def _describe_message(message: dict[str, Any], command: str | None) -> str:
    if command is not None:
        return f"命令 {command}（{COMMAND_LABELS.get(command, '机器人命令')}）"
    raw_text = message.get("text")
    if isinstance(raw_text, str):
        text = raw_text.strip()
        if text.split("@", 1)[0].strip().lower() == "/cancel":
            return "命令 /cancel（取消操作）"
        if is_valid_tron_address(text):
            return "TRON 地址消息"
    message_type = next((key for key in MESSAGE_LABELS if key in message), "")
    label = MESSAGE_LABELS.get(message_type, "服务消息")
    if (
        message_type == "text" and isinstance(raw_text, str) and not raw_text.lstrip().startswith("/")
        and not message.get("has_protected_content") and not _object(message.get("chat")).get("has_protected_content")
    ):
        # 保留原文中的空白和标点，先遮盖凭据，再转义换行和引号。
        redacted = LABELED_CREDENTIAL.sub(r"\g<label>[已隐藏]", raw_text)
        redacted = CREDENTIAL_URI.sub(r"\g<scheme>[已隐藏]@", redacted)
        redacted = TOKEN_LIKE.sub("[已隐藏]", redacted)
        redacted = KEY_LIKE.sub("[已隐藏]", redacted)
        return f"{label}｜正文 {json.dumps(redacted, ensure_ascii=False)}"
    return label


def _processed_message_text(
    update: dict[str, Any], result: UpdateResult, command: str | None, duration_ms: int,
) -> str:
    query = _object(update.get("callback_query"))
    message = _object(query.get("message") if query else update.get("message"))
    chat = _object(message.get("chat"))
    chat_label = CHAT_LABELS.get(str(chat.get("type")), "会话")
    sender_chat = _object(message.get("sender_chat")) if not query else {}
    sender = sender_chat or _object((query or message).get("from"))
    sender_label = _sender_label(sender, result.user_id, as_chat=bool(sender_chat))
    description = _describe_callback(update) if query else _describe_message(message, command)
    reply_label = "欢迎消息" if command == "/start" else "回复"
    outcome = f"已发送 {result.replies_sent} 条{reply_label}" if result.replies_sent else "本次未发送回复"
    return f"{chat_label}｜发送者 {sender_label}｜{description}｜{outcome}｜耗时 {duration_ms} 毫秒。"


class TelegramUpdateHandler(Protocol):
    def __call__(
        self, update: dict[str, Any], transport: TelegramTransport, /, *, bot: TelegramBot,
    ) -> UpdateResult: ...


class TelegramUpdateMiddleware(Protocol):
    """Call the next handler once on normal pass-through and propagate its failure."""

    def __call__(
        self,
        next_handler: TelegramUpdateHandler,
        update: dict[str, Any],
        transport: TelegramTransport,
        /,
        *,
        bot: TelegramBot,
    ) -> UpdateResult: ...


def compose_update_handler(
    handler: TelegramUpdateHandler, middleware: Sequence[TelegramUpdateMiddleware],
) -> TelegramUpdateHandler:
    """Wrap the handler with the first registered middleware on the outside."""
    for layer in reversed(middleware):
        handler = partial(layer, handler)
    return handler


def log_processed_message(
    next_handler: TelegramUpdateHandler,
    update: dict[str, Any],
    transport: TelegramTransport,
    *,
    bot: TelegramBot,
    emit: RuntimeEventSink,
) -> UpdateResult:
    """用中文记录已处理消息的发送者、类型和实际回复数。"""
    started = time.monotonic()
    result = next_handler(update, transport, bot=bot)
    if result.user_id is not None:
        command = result.command if command_registry.get(result.command) is not None else None
        duration_ms = elapsed_ms(started)
        emit(
            "INFO", "bot.message_processed", _processed_message_text(update, result, command, duration_ms), bot_id=bot.id,
            command=command,
            replies_sent=result.replies_sent, duration_ms=duration_ms,
        )
    return result


def build_update_pipeline(
    handler: TelegramUpdateHandler, *, emit: RuntimeEventSink,
) -> TelegramUpdateHandler:
    """Install the default middleware for single-pass and continuous polling."""
    return compose_update_handler(handler, [partial(log_processed_message, emit=emit)])
