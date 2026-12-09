from __future__ import annotations

import json
import logging
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Protocol, TypedDict
from urllib.error import HTTPError
from uuid import uuid4

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from botcore.models import (
    TelegramBot,
    TelegramBotUser,
    TelegramGroup,
    TelegramGroupMember,
    TelegramUpdateReceipt,
    TelegramUser,
)


logger = logging.getLogger(__name__)
REPLY_LEASE_DURATION = timedelta(minutes=2)
RECEIPT_RETENTION = timedelta(days=2)
MAX_TELEGRAM_IDENTIFIER = 2**63 - 1
SUPPORTED_COMMANDS = {"/start", "/id", "/chatid"}
MEMBER_MESSAGE_FIELDS = {
    "animation", "audio", "caption", "contact", "dice", "document", "game",
    "location", "photo", "poll", "sticker", "story", "text", "venue", "video",
    "video_note", "voice",
}


class TelegramReplyRejected(RuntimeError):
    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__(f"Telegram rejected the reply (HTTP {status_code})")


class TelegramReplyInProgress(RuntimeError):
    """Keep the polling offset before a reply owned by another worker."""


class TelegramTransport(Protocol):
    def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None: ...

    def get_updates(self, offset: int | None, timeout: int) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class TelegramBotIdentity:
    telegram_id: int
    name: str
    username: str | None


class TelegramBotAPITransport:
    def __init__(self, token: str, api_base: str = "https://api.telegram.org"):
        self.base_url = f"{api_base.rstrip('/')}/bot{token}"
        prefix, separator, _ = token.partition(":")
        # The prefix is the public bot ID and remains stable through token replacement.
        self.telegram_bot_id = 0
        if separator and len(prefix) <= 19 and prefix.isascii() and prefix.isdecimal():
            bot_id = int(prefix)
            if bot_id <= MAX_TELEGRAM_IDENTIFIER:
                self.telegram_bot_id = bot_id

    def _request(self, method: str, payload: dict[str, Any]) -> Any:
        data = urllib.parse.urlencode(payload).encode()
        with urllib.request.urlopen(f"{self.base_url}/{method}", data=data, timeout=60) as response:
            body = json.load(response)
        if body.get("ok") is not True:
            if method == "sendMessage" and body.get("error_code") in (400, 403):
                raise TelegramReplyRejected(body["error_code"])
            raise RuntimeError(f"Telegram API request failed: {method}")
        return body.get("result")

    def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if reply_markup:
            payload["reply_markup"] = json.dumps(reply_markup)
        try:
            self._request("sendMessage", payload)
        except HTTPError as exc:
            if exc.code in (400, 403):
                raise TelegramReplyRejected(exc.code) from None
            raise

    def get_updates(self, offset: int | None, timeout: int) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"timeout": timeout, "allowed_updates": json.dumps(["message"])}
        if offset is not None:
            payload["offset"] = offset
        updates = self._request("getUpdates", payload)
        if not isinstance(updates, list) or any(
            not isinstance(update, dict) or not _valid_update_id(update.get("update_id"))
            for update in updates
        ):
            raise ValueError("Invalid Telegram update batch")
        return updates

    def get_me(self) -> TelegramBotIdentity:
        profile = self._request("getMe", {})
        if not isinstance(profile, dict) or profile.get("is_bot") is not True:
            raise ValueError("Invalid Telegram bot profile")
        telegram_id = profile.get("id")
        first_name = profile.get("first_name")
        last_name = profile.get("last_name") or ""
        username = profile.get("username")
        if (
            type(telegram_id) is not int or not 0 < telegram_id <= MAX_TELEGRAM_IDENTIFIER
            or not isinstance(first_name, str) or not first_name.strip()
            or not isinstance(last_name, str)
            or (username is not None and not isinstance(username, str))
        ):
            raise ValueError("Invalid Telegram bot profile")
        self.telegram_bot_id = telegram_id
        name = f"{first_name} {last_name}".strip()
        return TelegramBotIdentity(telegram_id, name, username or None)


@dataclass(frozen=True)
class UpdateResult:
    user_id: int | None = None
    group_id: int | None = None
    replies_sent: int = 0
    command: str | None = None


@dataclass(frozen=True)
class MessageUpdate:
    message: dict[str, Any]
    sender: dict[str, Any]
    chat: dict[str, Any]
    chat_id: int
    text: str
    command: str | None


class Reply(TypedDict):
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


def _render_welcome(template: str, user: dict[str, Any], chat: dict[str, Any]) -> str:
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


def _build_reply_markup(bot: TelegramBot) -> dict[str, Any] | None:
    rows: dict[int, list[dict[str, str]]] = {}
    buttons = bot.buttons.filter(enabled=True).order_by("row", "position", "id")
    for button in buttons:
        rows.setdefault(button.row, []).append({"text": button.text, "url": button.url})
    if not rows:
        return None
    return {"inline_keyboard": [rows[row] for row in sorted(rows)]}


def _parse_message(update: dict[str, Any]) -> MessageUpdate | None:
    message = update.get("message") or {}
    sender = message.get("from") or {}
    chat = message.get("chat") or {}
    if not sender.get("id") or not chat.get("id"):
        return None
    text = (message.get("text") or "").split("@", 1)[0].strip().lower()
    command = text if text in SUPPORTED_COMMANDS else None
    return MessageUpdate(message, sender, chat, int(chat["id"]), text, command)


def _valid_update_id(value: Any) -> bool:
    return type(value) is int and 0 < value <= MAX_TELEGRAM_IDENTIFIER


def _capture_message(
    message: MessageUpdate, bot: TelegramBot,
) -> tuple[UpdateResult, list[dict[str, Any]]]:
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
    return result, welcome_users


def _plan_replies(
    message: MessageUpdate,
    bot: TelegramBot,
    welcome_users: list[dict[str, Any]],
) -> list[Reply]:
    replies: list[Reply] = []
    if message.command == "/start":
        welcome_users = [message.sender, *welcome_users]
    elif message.command == "/id":
        replies.append(Reply(chat_id=message.chat_id, text=f"用户 ID: {int(message.sender['id'])}", reply_markup=None))
    elif message.command == "/chatid":
        replies.append(Reply(chat_id=message.chat_id, text=f"群组 ID: {message.chat['id']}", reply_markup=None))

    if welcome_users:
        reply_markup = _build_reply_markup(bot)
        for user in welcome_users:
            replies.append(Reply(
                chat_id=message.chat_id,
                text=_render_welcome(bot.welcome_message, user, message.chat),
                reply_markup=reply_markup,
            ))
    return replies


@transaction.atomic
def _record_update(
    message: MessageUpdate, bot: TelegramBot, telegram_bot_id: int, update_id: int,
) -> tuple[TelegramUpdateReceipt, UpdateResult]:
    # Telegram retains incoming updates for at most one day and can reuse IDs after a week of inactivity.
    now = timezone.now()
    TelegramUpdateReceipt.objects.filter(bot=bot, created_at__lt=now - RECEIPT_RETENTION).filter(
        Q(send_lease_until__isnull=True) | Q(send_lease_until__lte=now),
    ).delete()
    receipt, created = TelegramUpdateReceipt.objects.get_or_create(
        bot=bot, telegram_bot_id=telegram_bot_id, update_id=update_id,
    )
    if not created:
        if not receipt.pending_replies:
            return receipt, UpdateResult()
        group_id = message.chat_id if message.chat.get("type") in TelegramGroup.GroupType.values else None
        return receipt, UpdateResult(user_id=int(message.sender["id"]), group_id=group_id, command=message.command)

    result, welcome_users = _capture_message(message, bot)
    receipt.pending_replies = _plan_replies(message, bot, welcome_users)
    if receipt.pending_replies:
        receipt.save(update_fields=["pending_replies"])
    return receipt, result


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
    """Persist message effects and resume unconfirmed replies for a Telegram update."""
    message = _parse_message(update)
    if message is None:
        return UpdateResult()

    bot = bot or TelegramBot.load_default()
    update_id = update.get("update_id")
    if update_id is None:
        # Local callers can still exercise standalone message handling without an update envelope.
        with transaction.atomic():
            result, welcome_users = _capture_message(message, bot)
            replies = _plan_replies(message, bot, welcome_users)
        for reply in replies:
            transport.send_message(**reply)
        return replace(result, replies_sent=len(replies))
    if not _valid_update_id(update_id):
        raise ValueError("Invalid Telegram update identifier")

    telegram_bot_id = getattr(transport, "telegram_bot_id", 0)
    if type(telegram_bot_id) is not int:
        telegram_bot_id = 0
    receipt, result = _record_update(message, bot, telegram_bot_id, update_id)
    return replace(result, replies_sent=_send_pending_replies(receipt, transport))
