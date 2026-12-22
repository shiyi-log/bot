"""仅为主动订阅的本人账号监听新私聊，按已确认的范围生成预览，不补拉历史。"""

import asyncio
import threading
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from time import monotonic

from asgiref.sync import ThreadSensitiveContext, sync_to_async
from django.db import close_old_connections, connections
from django.utils import timezone
from telethon import errors, events, types

from botcore.modules import module_enabled
from botcore.network import network_enabled
from botcore.network_health import generation, pulse
from botcore.runtime_logging import RuntimeEventSink, RuntimeWarningLimiter
from botcore.services import telegram_accounts
from botcore.services.bark_personal import private_accounts, queue_private_notice
from botcore.services.bark_preview import render_preview


REFRESH_SECONDS = 5
MAX_BACKOFF_SECONDS = 300
_SERVICE_SENDERS = {42777, 333000, 777000}


@dataclass(frozen=True, repr=False)
class _Target:
    account_id: int
    telegram_user_id: int
    updated_at: datetime
    revision: str | None = None

    def current(self):
        return private_accounts().filter(
            pk=self.account_id, telegram_id=self.telegram_user_id, updated_at=self.updated_at,
        )


def _blocked_reason(target: _Target | None = None) -> str:
    if not network_enabled("bark") or not network_enabled("telegram_account"):
        return "network_disabled"
    # 两次轮询之间快速关闭再开启也必须换连接，旧客户端不能在新周期继续接收。
    if target and target.revision and generation("bark_listener") != target.revision:
        return "network_disabled"
    if not module_enabled("bark", "accounts"):
        return "module_disabled"
    return ""


@sync_to_async
def _targets() -> tuple[set[_Target], str]:
    close_old_connections()
    # 交给原有的资格变更流程断开监听，保留监督循环以便恢复。
    if reason := _blocked_reason():
        return set(), reason
    revision = generation("bark_listener")
    targets = {
        _Target(*row, revision) for row in private_accounts().values_list("pk", "telegram_id", "updated_at")
    }
    return targets, "" if targets else "no_subscribers"


@sync_to_async
def _prepare(target: _Target):
    if _blocked_reason(target):
        return None
    account = target.current().first()
    if account is None:
        return None
    return telegram_accounts.prepare_listener_client(account)


async def _incoming_sender(client, event, target: _Target, since: datetime) -> types.User | None:
    if not event.is_private or event.out or event.is_group or event.is_channel or event.action:
        return None
    if type(event.id) is not int or event.id <= 0 or not isinstance(event.date, datetime):
        return None
    if timezone.is_naive(event.date) or event.date < since:
        return None
    sender_id = event.sender_id
    if type(sender_id) is not int or sender_id <= 0 or sender_id in _SERVICE_SENDERS:
        return None
    if sender_id == target.telegram_user_id or sender_id != event.chat_id:
        return None
    # 短更新可能只带用户编号。仅补查该用户的资料，不回查原消息。
    sender = event.sender
    if sender is None:
        if await sync_to_async(_blocked_reason)(target):
            return None
        sender = await asyncio.wait_for(client.get_entity(types.PeerUser(sender_id)), timeout=5)
    if (
        getattr(sender, "id", None) == sender_id and getattr(sender, "bot", None) is False
        and not getattr(sender, "support", False) and not getattr(sender, "deleted", False)
    ):
        return sender
    return None


async def _listen(
    target: _Target, emit: RuntimeEventSink, warnings: RuntimeWarningLimiter,
    activity: dict[_Target, str] | None = None,
) -> None:
    client = await _prepare(target)
    if client is None:
        return

    async def on_message(event):
        try:
            if await sync_to_async(_blocked_reason)(target):
                return
            sender = await _incoming_sender(client, event, target, since)
            if sender is None:
                return
            await sync_to_async(queue_private_notice)(
                account_id=target.account_id, telegram_user_id=target.telegram_user_id,
                message_id=event.id, received_at=event.date,
                # 仅在入队时确认授权且首次接收后才访问预览所需字段。
                preview=partial(render_preview, event, sender),
            )
        except Exception as error:
            if warnings.permits("event", type(error).__name__):
                emit("WARNING", "bark.private_enqueue_failed", "私聊提醒未能入队。", error_type=type(error).__name__)

    try:
        async with asyncio.timeout(telegram_accounts.OPERATION_TIMEOUT_SECONDS):
            await client.connect()
            if await sync_to_async(_blocked_reason)(target):
                return
            me = await client.get_me()
            if not me or me.bot or me.id != target.telegram_user_id:
                raise telegram_accounts.TelegramAccountError("无法核实账号身份。", code="identity_mismatch")
            # 连接期间账号可能被删除、更换或取消订阅，必须在接收更新前再次核对。
            if await sync_to_async(_blocked_reason)(target):
                return
            if not await target.current().aexists():
                return
            since = timezone.now().replace(microsecond=0)
            client.add_event_handler(on_message, events.NewMessage(incoming=True))
            await client.set_receive_updates(True)
            if activity is not None:
                activity[target] = "running"
        await client.disconnected
    finally:
        if activity is not None:
            activity.pop(target, None)
        with suppress(Exception):
            await asyncio.wait_for(client.disconnect(), timeout=5)


async def _watch(
    target: _Target, emit: RuntimeEventSink, warnings: RuntimeWarningLimiter,
    activity: dict[_Target, str] | None = None,
) -> None:
    delay = REFRESH_SECONDS
    # 是否仍具备监听资格由监督循环复核。停用、解绑或换号时会主动取消退避中的任务。
    while True:
        started = monotonic()
        retry_after = 0
        try:
            await _listen(target, emit, warnings, activity)
        except Exception as error:
            if activity is not None:
                activity[target] = "error"
            if isinstance(error, errors.FloodWaitError):
                retry_after = error.seconds
            if warnings.permits("listen", type(error).__name__):
                emit(
                    "WARNING", "bark.private_listener_failed", "私聊提醒监听暂不可用，将重试。",
                    error_type=type(error).__name__, retry_in_s=max(delay, retry_after),
                )
        if monotonic() - started >= MAX_BACKOFF_SECONDS:
            delay = REFRESH_SECONDS
        await asyncio.sleep(max(delay, retry_after))
        delay = min(delay * 2, MAX_BACKOFF_SECONDS)


async def _supervise(stop: threading.Event, emit: RuntimeEventSink) -> None:
    tasks: dict[_Target, asyncio.Task] = {}
    activity: dict[_Target, str] = {}
    warnings = RuntimeWarningLimiter()
    try:
        while not stop.is_set():
            try:
                targets, reason = await _targets()
            except Exception as error:
                # 授权不明时先停掉当前监听，等下一次成功读取后恢复。
                targets, reason = set(), "storage_error"
                if warnings.permits("targets", type(error).__name__):
                    emit(
                        "WARNING", "bark.private_accounts_failed", "读取私聊提醒设置失败，将重试。",
                        error_type=type(error).__name__, retry_in_s=REFRESH_SECONDS,
                    )
            removed = tasks.keys() - targets
            stale = [tasks.pop(key) for key in removed]
            for task in stale:
                task.cancel()
            await asyncio.gather(*stale, return_exceptions=True)
            for key in removed:
                activity.pop(key, None)
            for key in targets - tasks.keys():
                tasks[key] = asyncio.create_task(_watch(key, emit, warnings, activity))
            # 只有经 Telegram 校验身份、订阅更新并保持连接的客户端才算运行中。
            if reason:
                state = "error" if reason == "storage_error" else "waiting"
            elif "running" in activity.values():
                state = "running"
                if any(activity.get(target) != "running" for target in targets):
                    reason = "partial"
            elif "error" in activity.values():
                state, reason = "error", "listener_failed"
            else:
                state, reason = "waiting", "connecting"
            revision = next(iter(targets)).revision if targets else None
            await sync_to_async(pulse)("bark_listener", state=state, reason=reason, generation=revision)
            await asyncio.to_thread(stop.wait, min(REFRESH_SECONDS, 2))
    finally:
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
        await sync_to_async(pulse)("bark_listener", state="stopped")
        await sync_to_async(connections.close_all)()


def run_bark_incoming(stop: threading.Event, emit: RuntimeEventSink) -> None:
    """在独立线程内管理授权账号，不影响机器人轮询和私聊客服。"""
    async def run():
        async with ThreadSensitiveContext():
            await _supervise(stop, emit)

    if not stop.is_set():
        asyncio.run(run())
