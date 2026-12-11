from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, TypedDict
from uuid import uuid4

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from botcore.bot.button_modules import ButtonCallback, module_replies, parse_button_callback
from botcore.bot.private_support import (
    SupportCallback,
    parse_support_callback,
    support_callback_replies,
)
from botcore.bot.transport import TelegramReplyRejected, TelegramTransport, is_valid_update_id
from botcore.middleware import MessageContext, plan_message_replies
from botcore.middleware.commands import command_registry
from botcore.models import (
    TelegramBot,
    TelegramBotUser,
    TelegramGroup,
    TelegramGroupMember,
    TelegramUpdateReceipt,
    TelegramUser,
)


# Keep the component name used by existing runtime log readers.
logger = logging.getLogger("botcore.services.telegram")
REPLY_LEASE_DURATION = timedelta(minutes=2)
RECEIPT_RETENTION = timedelta(days=2)

MEMBER_MESSAGE_FIELDS = {
    "animation", "audio", "caption", "contact", "dice", "document", "game",
    "location", "photo", "poll", "sticker", "story", "text", "venue", "video",
    "video_note", "voice",
}


class TelegramReplyInProgress(RuntimeError):
    """Keep the polling offset before a reply owned by another worker."""


@dataclass(frozen=True)
class UpdateResult:
    """Summary of a persisted update and its confirmed replies."""

    user_id: int | None = None
    group_id: int | None = None
    replies_sent: int = 0
    command: str | None = None


@dataclass(frozen=True)
class MessageUpdate:
    """The message fields used by Bot processing and reply middleware."""

    message: dict[str, Any]
    sender: dict[str, Any]
    chat: dict[str, Any]
    chat_id: int
    text: str
    command: str | None

    @property
    def private_user_id(self) -> int | None:
        user_id = self.sender.get("id")
        chat_id = self.chat.get("id")
        if (
            self.chat.get("type") != "private" or type(chat_id) is not int or chat_id != user_id
            or not is_valid_update_id(user_id) or self.sender.get("is_bot") is True
            or self.message.get("sender_chat")
        ):
            return None
        return user_id


class Reply(TypedDict):
    """A pending outgoing Telegram message stored on an update receipt."""

    chat_id: int
    text: str
    reply_markup: dict[str, Any] | None


def _persist_user(data: dict[str, Any], bot: TelegramBot) -> tuple[TelegramUser, bool]:
    telegram_id = int(data["id"])
    defaults = {
        "username": data.get("username", ""),
        "first_name": data.get("first_name", ""),
        "last_name": data.get("last_name", ""),
        "language_code": data.get("language_code", ""),
        "is_bot": bool(data.get("is_bot", False)),
        "is_active": True,
    }
    user, _ = TelegramUser.objects.update_or_create(telegram_id=telegram_id, defaults=defaults)
    TelegramUser.objects.filter(pk=user.pk).update(message_count=F("message_count") + 1)
    user.refresh_from_db()
    bot_user, first_interaction = TelegramBotUser.objects.get_or_create(bot=bot, user=user)
    TelegramBotUser.objects.filter(pk=bot_user.pk).update(message_count=F("message_count") + 1)
    return user, first_interaction


def _persist_group(chat: dict[str, Any]) -> TelegramGroup | None:
    chat_type = chat.get("type")
    if chat_type not in {"group", "supergroup", "channel"}:
        return None
    group, _ = TelegramGroup.objects.update_or_create(
        telegram_id=int(chat["id"]),
        defaults={
            "title": chat.get("title", ""),
            "username": chat.get("username", ""),
            "group_type": chat_type,
            "is_active": True,
        },
    )
    TelegramGroup.objects.filter(pk=group.pk).update(message_count=F("message_count") + 1)
    group.refresh_from_db()
    return group


def _persist_group_member(
    message: dict[str, Any],
    bot: TelegramBot,
    group: TelegramGroup | None,
    user: TelegramUser,
    sender: dict[str, Any],
) -> TelegramGroupMember | None:
    if not group or group.group_type not in {TelegramGroup.GroupType.GROUP, TelegramGroup.GroupType.SUPERGROUP}:
        return None
    if message.get("sender_chat") or not MEMBER_MESSAGE_FIELDS.intersection(message):
        return None

    member, _ = TelegramGroupMember.objects.update_or_create(
        bot=bot,
        group=group,
        user=user,
        defaults={
            "username": sender.get("username", ""),
            "first_name": sender.get("first_name", ""),
            "last_name": sender.get("last_name", ""),
        },
    )
    TelegramGroupMember.objects.filter(pk=member.pk).update(message_count=F("message_count") + 1)
    member.refresh_from_db()
    return member


def _parse_message(update: dict[str, Any]) -> MessageUpdate | None:
    message = update.get("message") or {}
    sender = message.get("from") or {}
    chat = message.get("chat") or {}
    if not sender.get("id") or not chat.get("id"):
        return None
    raw_text = message.get("text") or ""
    text = raw_text.split("@", 1)[0].strip().lower()
    command = text if command_registry.get(text) is not None else None
    if command is None:
        verb = text.split(maxsplit=1)
        if verb and verb[0] in {"/monitor", "/shop_recharge"}:
            command = verb[0]
    return MessageUpdate(message, sender, chat, int(chat["id"]), text, command)


def _capture_message(
    message: MessageUpdate, bot: TelegramBot,
) -> tuple[UpdateResult, list[dict[str, Any]], TelegramUser]:
    user, first_interaction = _persist_user(message.sender, bot)
    group = _persist_group(message.chat)
    _persist_group_member(message.message, bot, group, user, message.sender)

    welcome_users = []
    if bot.welcome_enabled:
        new_members = message.message.get("new_chat_members") or []
        if group and new_members:
            for member in new_members:
                if member.get("is_bot"):
                    continue
                _persist_user(member, bot)
                welcome_users.append(member)
        elif message.chat.get("type") == "private" and first_interaction and not message.text.startswith("/"):
            welcome_users.append(message.sender)

    result = UpdateResult(
        user_id=user.telegram_id,
        group_id=group.telegram_id if group else None,
        command=message.command,
    )
    return result, welcome_users, user


def _plan_replies(
    message: MessageUpdate,
    bot: TelegramBot,
    welcome_users: list[dict[str, Any]],
    telegram_bot_id: int = 0,
    *,
    receipt_id: int | None = None,
    user: TelegramUser | None = None,
) -> list[Reply]:
    ctx = MessageContext(
        message=message, bot=bot, welcome_users=list(welcome_users), telegram_bot_id=telegram_bot_id,
        receipt_id=receipt_id, user=user,
    )
    plan_message_replies(ctx)
    return ctx.replies


def _get_update_receipt(
    bot: TelegramBot, telegram_bot_id: int, update_id: int,
) -> tuple[TelegramUpdateReceipt, bool]:
    # Telegram 更新最多保留一天，长时间空闲后可能复用更新编号。
    now = timezone.now()
    TelegramUpdateReceipt.objects.filter(bot=bot, created_at__lt=now - RECEIPT_RETENTION).filter(
        Q(send_lease_until__isnull=True) | Q(send_lease_until__lte=now),
    ).delete()
    return TelegramUpdateReceipt.objects.get_or_create(
        bot=bot, telegram_bot_id=telegram_bot_id, update_id=update_id,
    )


@transaction.atomic
def _record_update(
    message: MessageUpdate, bot: TelegramBot, telegram_bot_id: int, update_id: int,
) -> tuple[TelegramUpdateReceipt, UpdateResult]:
    receipt, created = _get_update_receipt(bot, telegram_bot_id, update_id)
    if not created:
        if not receipt.pending_replies:
            return receipt, UpdateResult()
        group_id = message.chat_id if message.chat.get("type") in TelegramGroup.GroupType.values else None
        return receipt, UpdateResult(user_id=int(message.sender["id"]), group_id=group_id, command=message.command)

    result, welcome_users, user = _capture_message(message, bot)
    # 用户行已由 _persist_user 锁定。监听变更、客服任务和待发回复沿用更新回执事务。
    receipt.pending_replies = _plan_replies(
        message, bot, welcome_users, telegram_bot_id, receipt_id=receipt.pk, user=user,
    )
    if receipt.pending_replies:
        receipt.save(update_fields=["pending_replies"])
    return receipt, result


@transaction.atomic
def _record_button_callback(
    callback: ButtonCallback | SupportCallback, bot: TelegramBot, telegram_bot_id: int, update_id: int,
) -> TelegramUpdateReceipt:
    # 模块操作和待发回复一并提交，发送失败时只重试回复。
    receipt, created = _get_update_receipt(bot, telegram_bot_id, update_id)
    if created:
        if isinstance(callback, SupportCallback):
            receipt.pending_replies = support_callback_replies(callback, bot, telegram_bot_id)
        else:
            receipt.pending_replies = module_replies(callback, bot, telegram_bot_id)
        if receipt.pending_replies:
            receipt.save(update_fields=["pending_replies"])
    return receipt


def _send_pending_replies(receipt: TelegramUpdateReceipt, transport: TelegramTransport) -> int:
    if not receipt.pending_replies:
        return 0

    lease_id = uuid4()
    now = timezone.now()
    claimed = TelegramUpdateReceipt.objects.filter(pk=receipt.pk).filter(
        Q(send_lease_until__isnull=True) | Q(send_lease_until__lte=now),
    ).update(send_lease_id=lease_id, send_lease_until=now + REPLY_LEASE_DURATION)
    if not claimed:
        raise TelegramReplyInProgress("Another worker is sending replies for this update")

    owned = TelegramUpdateReceipt.objects.filter(pk=receipt.pk, send_lease_id=lease_id)
    replies_sent = 0
    try:
        # Read after acquiring the lease in case a concurrent replay already made progress.
        pending = owned.values_list("pending_replies", flat=True).get()
        for index, reply in enumerate(pending, start=1):
            rejected_status = None
            try:
                transport.send_message(**reply)
            except TelegramReplyRejected as exc:
                rejected_status = exc.status_code
            else:
                replies_sent += 1
            # A crash between sendMessage and this write leaves its outcome unknown.
            if not owned.update(
                pending_replies=pending[index:], send_lease_until=timezone.now() + REPLY_LEASE_DURATION,
            ):
                raise TelegramReplyInProgress("Reply lease expired before the outcome could be recorded")
            if rejected_status is not None:
                logger.error(
                    "bot.reply_rejected bot_id=%d http_status=%d Telegram 拒绝了这条回复。",
                    receipt.bot_id, rejected_status,
                )
    finally:
        owned.update(send_lease_id=None, send_lease_until=None)
    return replies_sent


def handle_update(
    update: dict[str, Any],
    transport: TelegramTransport,
    bot: TelegramBot | None = None,
) -> UpdateResult:
    """记录消息或按钮的处理结果，并续发尚未确认的回复。"""
    callback = parse_button_callback(update) or parse_support_callback(update)
    if callback is not None:
        update_id = update.get("update_id")
        if not is_valid_update_id(update_id):
            raise ValueError("Invalid Telegram update identifier")
        bot = bot or TelegramBot.load_default()
        receipt = _record_button_callback(callback, bot, _public_bot_id(transport), update_id)
        try:
            transport.answer_callback_query(callback.callback_id)
        except (OSError, RuntimeError, ValueError) as exc:
            logger.debug("bot.callback_answer_failed bot_id=%d error_type=%s", bot.pk, type(exc).__name__)
        user_id = callback.admin_chat_id if isinstance(callback, SupportCallback) else callback.sender["id"]
        return UpdateResult(user_id=user_id, replies_sent=_send_pending_replies(receipt, transport))

    message = _parse_message(update)
    if message is None:
        return UpdateResult()

    bot = bot or TelegramBot.load_default()
    update_id = update.get("update_id")
    if update_id is None:
        # Local callers can still exercise standalone message handling without an update envelope.
        with transaction.atomic():
            result, welcome_users, _ = _capture_message(message, bot)
            replies = _plan_replies(message, bot, welcome_users)
        for reply in replies:
            transport.send_message(**reply)
        return replace(result, replies_sent=len(replies))
    if not is_valid_update_id(update_id):
        raise ValueError("Invalid Telegram update identifier")

    receipt, result = _record_update(message, bot, _public_bot_id(transport), update_id)
    return replace(result, replies_sent=_send_pending_replies(receipt, transport))


def _public_bot_id(transport: TelegramTransport) -> int:
    bot_id = getattr(transport, "telegram_bot_id", 0)
    return bot_id if is_valid_update_id(bot_id) else 0
