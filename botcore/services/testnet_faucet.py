"""在 Bot 内核实个人账号与群组，只接受指定测试网的固定领币动作。"""

import asyncio
import hashlib
import hmac
import re
import time
from contextlib import suppress
from datetime import UTC, datetime

from asgiref.sync import async_to_sync, sync_to_async
from telethon import errors, functions, types

from botcore.models import TelegramLoginAccount
from botcore.services import telegram_accounts
from botcore.tron.addresses import is_valid_tron_address


ENGLISH_GROUP = "TronOfficialDevelopersGroupEn"
# 仅采用 TRON 官方开发者文档公布的邀请链接，调用方只传群组代号。
GROUP_INVITES = {"zh1": "C2AxlIxQr5Q0ZjRl", "zh2": "ki9p_5GV2dUwYWQ9"}
GROUP_CHOICES = ("en", *GROUP_INVITES)
COMMANDS = {
    ("nile", "trx"): "!nile",
    ("nile", "usdt"): "!nile_usdt",
    ("shasta", "trx"): "!shasta",
    ("shasta", "usdt"): "!shasta_usdt",
}
SEND_DENIALS = {
    errors.UserBannedInChannelError: "user_banned_in_channel",
    errors.ChatRestrictedError: "chat_restricted",
    errors.ChatSendPlainForbiddenError: "chat_send_plain_forbidden",
    errors.ChatWriteForbiddenError: "write_denied",
}


def _has_username(user) -> bool:
    def has_name(item) -> bool:
        name = getattr(item, "username", None)
        return isinstance(name, str) and bool(name.strip())

    return has_name(user) or any(
        getattr(alias, "active", None) is True and has_name(alias)
        for alias in (getattr(user, "usernames", None) or ())
    )


def _group_muted(group) -> bool:
    # 只判断当前账号的限制，群组默认权限和媒体禁令不代表个人被禁言。
    rights = getattr(group, "banned_rights", None)
    if not any(getattr(rights, flag, None) is True for flag in ("view_messages", "send_messages", "send_plain")):
        return False
    until = getattr(rights, "until_date", None)
    if isinstance(until, datetime):
        if until.tzinfo is None:
            until = until.replace(tzinfo=UTC)
        until = until.timestamp()
    # Telethon 将永久限制的零时间戳解析为 Unix 纪元。
    return until is None or until == 0 or until > time.time()


def _account_key(telegram_id: int) -> str:
    # 与独立登录共用同一标识，本地账号记录编号可能在重新登录后变化。
    return hashlib.sha256(f"nile-faucet:v1:{telegram_id}".encode("ascii")).hexdigest()


def request_tokens(
    *, account_id: int, network: str, asset: str, address: str, send: bool,
    group: str = "en", cooldown_key: bool = False, expected_account_key: str | None = None,
) -> dict:
    command = COMMANDS.get((network, asset))
    if group not in GROUP_CHOICES or not command or not is_valid_tron_address(address) or account_id <= 0:
        return {"status": "blocked", "reason": "invalid_input"}
    if cooldown_key and send:
        return {"status": "blocked", "reason": "invalid_input"}
    if expected_account_key is not None and (
        not send
        or not isinstance(expected_account_key, str)
        or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_account_key)
    ):
        return {"status": "blocked", "reason": "invalid_input"}
    if not telegram_accounts.background_network_enabled():
        return {"status": "blocked", "reason": "network_disabled"}
    accounts = TelegramLoginAccount.objects.filter(
        pk=account_id, status=TelegramLoginAccount.Status.LOGGED_IN, telegram_id__gt=0,
    )
    if not send:
        # 预检只查询本地身份，不打开客户端或读取会话。
        telegram_id = accounts.values_list("telegram_id", flat=True).first()
        if telegram_id is None:
            return {"status": "blocked", "reason": "account"}
        if cooldown_key:
            return {"status": "ready", "cooldown_key": _account_key(telegram_id)}
        return {"status": "ready"}
    account = accounts.first()
    if not account:
        return {"status": "blocked", "reason": "account"}
    if expected_account_key is not None and not hmac.compare_digest(
        expected_account_key.lower(), _account_key(account.telegram_id)
    ):
        return {"status": "blocked", "reason": "account"}
    try:
        client = telegram_accounts.prepare_logged_in_client(account, request_retries=0)
    except telegram_accounts.TelegramAccountError as error:
        reason = "network_disabled" if error.code == "network_disabled" else "configuration"
        return {"status": "blocked", "reason": reason}
    except ValueError:
        return {"status": "blocked", "reason": "configuration"}
    return async_to_sync(_send)(client, account, f"{command} {address}", group)


async def _send(client, account: TelegramLoginAccount, command: str, group_id: str) -> dict:
    sending = False
    allowed = sync_to_async(telegram_accounts.background_network_enabled)
    disabled = {"status": "blocked", "reason": "network_disabled"}
    try:
        async with asyncio.timeout(30):
            if not await allowed():
                return disabled
            await client.connect()
            if not await allowed():
                return disabled
            if not await client.is_user_authorized():
                return {"status": "blocked", "reason": "account"}
            if not await allowed():
                return disabled
            user = await client.get_me()
            if not user or user.bot or user.id != account.telegram_id:
                return {"status": "blocked", "reason": "account"}
            if not _has_username(user):
                return {"status": "blocked", "reason": "username_required"}
            if not await allowed():
                return disabled
            if group_id == "en":
                group = await client.get_entity(ENGLISH_GROUP)
                if (getattr(group, "username", None) or "").casefold() != ENGLISH_GROUP.casefold():
                    return {"status": "blocked", "reason": "group_mismatch"}
            else:
                # 只读检查邀请，能预览群资料不代表账号已加入。
                try:
                    invite = await client(functions.messages.CheckChatInviteRequest(hash=GROUP_INVITES[group_id]))
                except (errors.InviteHashExpiredError, errors.InviteHashInvalidError, errors.InviteHashEmptyError):
                    return {"status": "blocked", "reason": "invite_invalid"}
                if not isinstance(invite, types.ChatInviteAlready):
                    return {"status": "blocked", "reason": "not_member"}
                group = invite.chat
            if not getattr(group, "megagroup", False):
                return {"status": "blocked", "reason": "group_mismatch"}
            if group.left:
                return {"status": "blocked", "reason": "not_member"}
            if _group_muted(group):
                return {"status": "blocked", "reason": "group_muted"}
            # 连接期间账号可能被注销、替换或删除，发送前核对同一条登录记录。
            if not await TelegramLoginAccount.objects.filter(
                pk=account.pk, telegram_id=user.id, status=TelegramLoginAccount.Status.LOGGED_IN,
                updated_at=account.updated_at,
            ).aexists():
                return {"status": "blocked", "reason": "account"}
            # 核对账号和群组期间可能已停用，发送前再读取一次当前许可。
            if not await allowed():
                return disabled
        sending = True
        async with asyncio.timeout(30):
            result = await client.send_message(group, command, parse_mode=None, link_preview=False)
        return {"status": "sent" if result and result.id else "unknown"}
    except (errors.FloodWaitError, errors.FloodPremiumWaitError, errors.SlowModeWaitError) as error:
        return {"status": "limited", "seconds": max(1, error.seconds)}
    except tuple(SEND_DENIALS) as error:
        # 查询群组时被拒不能推断账号发言受限。只在实际发送时细分原因。
        reason = SEND_DENIALS.get(type(error), "write_denied") if sending else "access_denied"
        return {"status": "blocked", "reason": reason}
    except Exception:
        # 发起请求后不能由断线推断失败，也不要把 Telegram 的原始异常传给外部进程。
        return {"status": "unknown"} if sending else {"status": "blocked", "reason": "connection"}
    finally:
        with suppress(Exception):
            await asyncio.wait_for(client.disconnect(), timeout=5)
