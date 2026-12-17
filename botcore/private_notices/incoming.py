"""处理 Telegram 官方授权事件，只为有效授权范围内的新来信生成通知。"""

from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import uuid4

from django.utils import timezone
from django.utils.crypto import salted_hmac

from botcore.bot.transport import is_valid_update_id, telegram_bot_id_from_token
from botcore.crypto import decrypt_text, encrypt_text
from botcore.models import TelegramBot
from botcore.modules import module_enabled
from botcore.private_notices.models import NoticeChannel, PrivateConnection
from botcore.private_notices.preferences import cancel_pending, clear_preferences
from botcore.private_notices.providers import network_enabled
from botcore.private_notices.switches import is_allowed


_TYPES = {
    "text": "文字", "photo": "图片", "animation": "动图", "sticker": "贴纸", "video": "视频",
    "video_note": "视频留言", "voice": "语音", "audio": "音频", "document": "文件", "poll": "投票",
    "location": "位置", "venue": "地点", "contact": "联系人", "dice": "骰子", "story": "动态",
}
_SERVICE_SENDERS = {42777, 333000, 777000}


def _connection_hash(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > 512:
        return ""
    return sha256(value.encode()).hexdigest()


def _update_connection(bot: TelegramBot, telegram_bot_id: int, update_id: int, data: dict) -> None:
    owner, active = data.get("user"), data.get("is_enabled")
    identity = _connection_hash(data.get("id"))
    if not isinstance(owner, dict) or not identity or type(active) is not bool:
        return
    user_id = owner.get("id")
    if not is_valid_update_id(user_id) or owner.get("is_bot") is not False:
        return
    if active and (not is_valid_update_id(data.get("user_chat_id")) or data["user_chat_id"] != user_id):
        return
    now = timezone.now()
    scope = {"bot": bot, "telegram_bot_id": telegram_bot_id}
    # 模块暂停期间仍须让已有授权失效，避免重开时恢复已撤销或范围已变化的推送。
    if not module_enabled("private_notices") and not PrivateConnection.objects.filter(
        **scope, owner_id=user_id, active=True,
    ).exists():
        return
    # 同一公开机器人下，连接标识不能被另一账号认领。
    if PrivateConnection.objects.filter(**scope, connection_hash=identity).exclude(owner_id=user_id).exists():
        return
    connection, created = PrivateConnection.objects.select_for_update().get_or_create(
        **scope, owner_id=user_id, defaults={"connection_hash": identity},
    )
    # Telegram 长时间空闲后可能重置更新编号。在正常重放窗口内拒绝过期更新。
    if not created and connection.updated_at > now - timedelta(days=2) and update_id <= connection.last_update_id:
        return
    if not active or connection.connection_hash != identity:
        clear_preferences(connection)
    elif not created:
        # 聊天范围变化时无法知道旧消息是否仍在范围内，取消待发并要求重新确认。
        connection.channels.update(enabled=False, enabled_at=None, revision=uuid4())
        cancel_pending(connection.channels.all())
    connection.connection_hash = identity
    connection.revision = uuid4()
    connection.active = active
    connection.last_update_id = update_id
    connection.updated_at = now
    connection.save()


def _allows(connection: PrivateConnection, text: str, hour: int) -> bool:
    start, end = connection.quiet_start, connection.quiet_end
    if start is not None and end is not None:
        quiet = start <= hour < end if start < end else hour >= start or hour < end
        if quiet:
            return False
    if not connection.include_words and not connection.exclude_words:
        return True
    text = text.casefold()
    for value, positive in ((connection.exclude_words, False), (connection.include_words, True)):
        if value:
            words = decrypt_text(value).casefold().split()
            if not words or any(word in text for word in words) != positive:
                return False
    return True


def _body(mode: str, sender: dict, date: datetime, kind: str, text: str) -> str:
    if mode not in {"summary", "full"}:
        return "Telegram 有新私信"
    name = " ".join(
        value for key in ("first_name", "last_name") if isinstance(value := sender.get(key), str)
    )
    name = " ".join(name.split())[:128] or "未显示姓名"
    summary = f"发件人 {name} · {date:%Y-%m-%d %H:%M}（北京时间） · {kind}"
    return f"{summary}\n{text[:1000]}" if mode == "full" and text else summary


def _enqueue(bot: TelegramBot, telegram_bot_id: int, message: dict) -> None:
    sender, chat = message.get("from"), message.get("chat")
    if not isinstance(sender, dict) or not isinstance(chat, dict) or chat.get("type") != "private":
        return
    sender_id, message_id = sender.get("id"), message.get("message_id")
    identity = _connection_hash(message.get("business_connection_id"))
    if (
        not identity or not is_valid_update_id(sender_id) or not is_valid_update_id(message_id)
        or not is_valid_update_id(chat.get("id")) or sender_id != chat["id"]
        or sender.get("is_bot") is not False or sender_id in _SERVICE_SENDERS
        or message.get("sender_business_bot") or message.get("sender_chat") or message.get("is_from_offline")
        or message.get("has_protected_content")
    ):
        return
    kind = next((label for key, label in _TYPES.items() if key in message), None)
    timestamp = message.get("date")
    now = timezone.now()
    if not kind or type(timestamp) is not int or not now.timestamp() - 3600 < timestamp <= now.timestamp() + 60:
        return
    connection = PrivateConnection.objects.select_for_update().filter(
        bot=bot, telegram_bot_id=telegram_bot_id, connection_hash=identity, active=True,
    ).first()
    if not connection or sender_id == connection.owner_id:
        return
    text = message.get("text", message.get("caption", ""))
    date = datetime.fromtimestamp(timestamp, tz=timezone.get_default_timezone())
    if not isinstance(text, str) or not _allows(connection, text, date.hour):
        return
    if not is_allowed(
        bot_id=bot.pk, telegram_bot_id=telegram_bot_id, owner_id=connection.owner_id,
        category="private", observed_at=date,
    ):
        return
    # 摘要只用于同一会话内去重，无需保存对方 ID、原消息编号或完整更新。
    fingerprint = salted_hmac(
        "botcore.private-notices.message", f"{identity}:{sender_id}:{message_id}", algorithm="sha256",
    ).hexdigest()
    for route in connection.channels.filter(enabled=True, enabled_at__isnull=False):
        if route.channel == NoticeChannel.Channel.BARK and not module_enabled("bark"):
            continue
        if not network_enabled(route.channel) or date <= route.enabled_at:
            continue
        route.deliveries.get_or_create(
            message_hash=fingerprint,
            defaults={
                "revision": route.revision, "body": encrypt_text(_body(route.mode, sender, date, kind, text)),
                "created_at": now, "next_attempt_at": now,
            },
        )


def process_business_update(bot: TelegramBot, telegram_bot_id: int, update: dict) -> None:
    """调用方已在更新回执事务内，禁用外发时仍接收撤销。"""
    if not is_valid_update_id(telegram_bot_id):
        return
    data, message = update.get("business_connection"), update.get("business_message")
    if isinstance(data, dict):
        if data.get("is_enabled") is not False:
            current = TelegramBot.objects.filter(pk=bot.pk, enabled=True).first()
            # 首批更新可能早于公开身份落库。只暂存匹配当前令牌的连接，渠道仍需身份同步后开启。
            if not current or (current.telegram_id or telegram_bot_id_from_token(current.resolve_token())) != telegram_bot_id:
                return
        _update_connection(bot, telegram_bot_id, update["update_id"], data)
    elif isinstance(message, dict) and module_enabled("private_notices") and network_enabled() and TelegramBot.objects.filter(
        pk=bot.pk, enabled=True, telegram_id=telegram_bot_id,
    ).exists():
        _enqueue(bot, telegram_bot_id, message)
