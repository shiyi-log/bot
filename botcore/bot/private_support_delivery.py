from collections.abc import Callable
from datetime import datetime, timedelta
from http.client import HTTPException
from typing import Any, Protocol
from urllib.error import HTTPError
from uuid import uuid4

from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, QuerySet
from django.utils import timezone

from botcore.bot.support_config import support_admin_allowlist
from botcore.bot.transport import (
    DEFAULT_RATE_LIMIT_SECONDS,
    TelegramBotAPITransport,
    TelegramBotIdentity,
    TelegramCredentialsRejected,
    TelegramNetworkDisabled,
    TelegramRateLimited,
    TelegramReplyRejected,
    is_valid_update_id,
)
from botcore.models import PrivateSupportTask, SupportReplyLink, TelegramBot
from botcore.tron.address_lookup import AddressLookupReply, build_address_lookup_reply

BATCH_SIZE = 30
LEASE_DURATION = timedelta(seconds=90)
LINK_LIFETIME = timedelta(days=7)
TERMINAL_TASK_RETENTION = timedelta(days=7)
CLEANUP_BATCH_SIZE = 200
BACKOFF = (30, 60, 120, 240)
MAX_ATTEMPTS = len(BACKOFF) + 1
CREDENTIAL_RECHECK_SECONDS = 300
LOOKUP_UNAVAILABLE = "暂时无法查询该 TRON 地址，请稍后重试。"
NETWORK_ERRORS = (HTTPException, OSError, RuntimeError, ValueError)
RESULTS = ("sent", "failed", "cancelled", "retried", "deferred", "skipped")

Kind = PrivateSupportTask.Kind
Status = PrivateSupportTask.Status


class SupportTransport(Protocol):
    def get_me(self) -> TelegramBotIdentity: ...

    def send_message(
        self, chat_id: int, text: str, reply_markup: dict[str, Any] | None = None,
        *, entities: list[dict[str, Any]] | None = None,
    ) -> None: ...

    def send_message_with_id(
        self, chat_id: int, text: str, reply_markup: dict[str, Any] | None = None,
    ) -> int: ...

    def copy_message(
        self, chat_id: int, from_chat_id: int, message_id: int, *, reply_to_message_id: int | None = None,
    ) -> int: ...


def _telegram_transport(token: str) -> SupportTransport:
    return TelegramBotAPITransport(token, send_timeout=10)


def _ready_bots(now: datetime) -> QuerySet[TelegramBot]:
    # 关联条件留在 EXISTS 内，避免 MySQL 将跨表更新拆成先查主键再无条件覆盖租约。
    return TelegramBot.objects.filter(
        Q(private_support_retry_at__isnull=True) | Q(private_support_retry_at__lte=now),
        pk=OuterRef("bot_id"), enabled=True,
    )


def _due(now: datetime) -> QuerySet[PrivateSupportTask]:
    return PrivateSupportTask.objects.filter(
        Exists(_ready_bots(now)), Q(lease_until__isnull=True) | Q(lease_until__lte=now),
        status=Status.PENDING, next_attempt_at__lte=now,
    )


def _required_admin(task: PrivateSupportTask) -> int | None:
    if task.kind == Kind.FORWARD:
        return task.chat_id
    if task.kind == Kind.REPLY or (task.kind == Kind.NOTICE and task.actor_chat_id == task.chat_id):
        return task.actor_chat_id
    return None


def _valid_destination(task: PrivateSupportTask) -> bool:
    if not is_valid_update_id(task.chat_id) or not isinstance(task.payload, dict):
        return False
    if task.kind in {Kind.FORWARD, Kind.REPLY} and (
        not is_valid_update_id(task.source_message_id)
        or not is_valid_update_id(task.actor_chat_id)
        or task.actor_chat_id == task.chat_id
    ):
        return False
    return True


def _enqueue_notice(task: PrivateSupportTask, chat_id: int, text: str, *, admin: bool = False) -> None:
    PrivateSupportTask.objects.get_or_create(
        bot_id=task.bot_id, telegram_bot_id=task.telegram_bot_id, receipt_id=task.receipt_id,
        kind=Kind.NOTICE, chat_id=chat_id,
        defaults={
            "actor_chat_id": chat_id if admin else 0, "payload": {"text": text}, "next_attempt_at": timezone.now(),
        },
    )


def _forward_receipt(task: PrivateSupportTask, status: Status) -> None:
    if not is_valid_update_id(task.actor_chat_id):
        return
    if status == Status.SENT:
        _enqueue_notice(task, task.actor_chat_id, "已转发给管理员。")
        return
    siblings = PrivateSupportTask.objects.filter(
        bot_id=task.bot_id, telegram_bot_id=task.telegram_bot_id, receipt_id=task.receipt_id,
        kind=Kind.FORWARD, actor_chat_id=task.actor_chat_id,
    )
    if not siblings.filter(status__in=(Status.SENT, Status.PENDING)).exists():
        _enqueue_notice(task, task.actor_chat_id, "暂时无法联系到管理员，请稍后重试。")


def _finish(
    owned: QuerySet[PrivateSupportTask],
    task: PrivateSupportTask,
    status: Status,
    copied_id: int | None = None,
) -> str:
    now = timezone.now()
    with transaction.atomic():
        updated = owned.update(status=status, finished_at=now, payload={}, lease_id=None, lease_until=None)
        if not updated:
            return "skipped"
        if task.kind == Kind.FORWARD:
            # SQLite 先写入任务取得写锁，其他数据库用机器人行串行生成同一条用户回执。
            TelegramBot.objects.select_for_update().only("pk").get(pk=task.bot_id)
            if status == Status.SENT:
                SupportReplyLink.objects.bulk_create([
                    SupportReplyLink(
                        bot_id=task.bot_id, telegram_bot_id=task.telegram_bot_id, admin_chat_id=task.chat_id,
                        admin_message_id=message_id, user_chat_id=task.actor_chat_id,
                        user_message_id=task.source_message_id, expires_at=now + LINK_LIFETIME,
                        forward_task_id=task.pk,
                    )
                    for message_id in dict.fromkeys((task.header_message_id, copied_id))
                ])
            _forward_receipt(task, status)
        if task.kind == Kind.REPLY and status != Status.CANCELLED and is_valid_update_id(task.actor_chat_id):
            _enqueue_notice(
                task, task.actor_chat_id, "回复已发送。" if status == Status.SENT else "回复发送失败。", admin=True,
            )
    return status


def _defer_bot(owned: QuerySet[PrivateSupportTask], task: PrivateSupportTask, delay: int) -> str:
    retry_at = timezone.now() + timedelta(seconds=delay)
    with transaction.atomic():
        # 退还本次因机器人限流或凭据问题占用的任务尝试次数。
        updated = owned.update(next_attempt_at=retry_at, attempts=F("attempts") - 1)
        if not updated:
            return "skipped"
        TelegramBot.objects.filter(pk=task.bot_id).filter(
            Q(private_support_retry_at__isnull=True) | Q(private_support_retry_at__lt=retry_at),
        ).update(private_support_retry_at=retry_at)
    return "deferred"


def _rendered(owned: QuerySet[PrivateSupportTask], reply: AddressLookupReply) -> bool:
    return bool(owned.update(payload={"rendered": reply}, attempts=0))


def _retry_or_finish(
    owned: QuerySet[PrivateSupportTask], task: PrivateSupportTask, *, lookup_error: bool = False,
) -> str:
    if task.attempts >= MAX_ATTEMPTS:
        if lookup_error:
            rendered = _rendered(owned, {"text": LOOKUP_UNAVAILABLE, "reply_markup": None})
            return "retried" if rendered else "skipped"
        return _finish(owned, task, Status.FAILED)
    retry_at = timezone.now() + timedelta(seconds=BACKOFF[task.attempts - 1])
    return "retried" if owned.update(next_attempt_at=retry_at) else "skipped"


def _telegram_failure(owned: QuerySet[PrivateSupportTask], task: PrivateSupportTask, error: Exception) -> str:
    if isinstance(error, TelegramNetworkDisabled):
        # 停用发生在实际请求前，保留已发的客服消息头并退还未使用的尝试次数。
        owned.filter(attempts__gt=0).update(attempts=F("attempts") - 1)
        return "skipped"
    if isinstance(error, TelegramRateLimited):
        return _defer_bot(owned, task, error.retry_after)
    status = error.code if isinstance(error, HTTPError) else None
    if status == 429:
        return _defer_bot(owned, task, DEFAULT_RATE_LIMIT_SECONDS)
    if status == 401 or isinstance(error, TelegramCredentialsRejected):
        return _defer_bot(owned, task, CREDENTIAL_RECHECK_SECONDS)
    if isinstance(error, TelegramReplyRejected) or (status is not None and 400 <= status < 500 and status != 408):
        return _finish(owned, task, Status.FAILED)
    return _retry_or_finish(owned, task)


def _context(
    owned: QuerySet[PrivateSupportTask], token: str | None = None, identity: int | None = None,
) -> tuple[PrivateSupportTask, list[object] | None] | str:
    now = timezone.now()
    current = owned.filter(Exists(_ready_bots(now)), lease_until__gt=now)
    task = current.select_related("bot").first()
    if task is None:
        return "skipped"
    if token is not None and task.bot.resolve_token() != token:
        # 令牌已更换，退还旧令牌流程已占用的任务尝试次数。
        owned.filter(attempts__gt=0).update(attempts=F("attempts") - 1)
        return "deferred"
    if not _valid_destination(task) or (identity is not None and task.telegram_bot_id != identity):
        return _finish(current, task, Status.CANCELLED)
    admin = _required_admin(task)
    if admin is None:
        return task, None
    allowlist = support_admin_allowlist(task.bot_id, task.telegram_bot_id)
    if allowlist is None or admin not in allowlist.ids:
        return _finish(current, task, Status.CANCELLED)
    return task, allowlist.stored


def _reserve(
    owned: QuerySet[PrivateSupportTask], task: PrivateSupportTask, *, admin_allowlist: list[object] | None,
    new_attempt: bool,
) -> bool:
    now = timezone.now()
    ready = _ready_bots(now).filter(
        token_ciphertext=task.bot.token_ciphertext, token_env_var=task.bot.token_env_var,
    )
    if admin_allowlist is not None:
        # 名单和机器人身份必须在最后一次写入时仍有效。写入后已开始的外部请求可以完成。
        ready = ready.filter(
            support_settings__telegram_bot_id=task.telegram_bot_id,
            support_settings__admin_chat_ids=admin_allowlist,
        )
    guarded = owned.filter(Exists(ready), lease_until__gt=now, attempts=task.attempts)
    fields: dict[str, Any] = {"lease_until": now + LEASE_DURATION}
    if new_attempt:
        fields["attempts"] = F("attempts") + 1
    if not guarded.update(**fields):
        return False
    if new_attempt:
        task.attempts += 1
    return True


def _header(task: PrivateSupportTask) -> tuple[str, dict[str, Any]]:
    label = " ".join(str(task.payload.get("label") or "用户").split())[:128]
    username = " ".join(str(task.payload.get("username") or "").split())[:64]
    content_type = " ".join(str(task.payload.get("content_type") or "消息").split())[:32]
    sender = f"{label} (@{username.lstrip('@')})" if username else label
    return f"客服消息\n来自：{sender}\n类型：{content_type}", {
        "inline_keyboard": [[{"text": "回复用户", "callback_data": f"support:reply:{task.reference.hex}"}]],
    }


def cleanup_expired_reply_links() -> int:
    """分批移除过期的客服回复映射。"""
    expired = SupportReplyLink.objects.filter(expires_at__lte=timezone.now())
    ids = list(expired.order_by("pk").values_list("pk", flat=True)[:CLEANUP_BATCH_SIZE])
    if not ids:
        return 0
    _, counts = expired.filter(pk__in=ids).delete()
    return counts.get(SupportReplyLink._meta.label, 0)


def cleanup_expired_support_tasks() -> int:
    """保留仍有任务或可用回复映射的回执。"""
    now = timezone.now()
    cutoff = now - TERMINAL_TASK_RETENTION
    recent_or_pending = PrivateSupportTask.objects.filter(receipt_id=OuterRef("receipt_id")).filter(
        Q(status=Status.PENDING) | Q(finished_at__isnull=True) | Q(finished_at__gt=cutoff),
    )
    active_links = SupportReplyLink.objects.filter(forward_task_id=OuterRef("pk"), expires_at__gt=now)
    expired = PrivateSupportTask.objects.filter(
        ~Exists(recent_or_pending), ~Exists(active_links),
        status__in=(Status.SENT, Status.FAILED, Status.CANCELLED), finished_at__lte=cutoff,
    )
    ids = list(expired.order_by("pk").values_list("pk", flat=True)[:CLEANUP_BATCH_SIZE])
    if not ids:
        return 0
    _, counts = expired.filter(pk__in=ids).delete()
    return counts.get(PrivateSupportTask._meta.label, 0)


class PrivateSupportDelivery:
    def __init__(
        self,
        transport_factory: Callable[[str], SupportTransport] = _telegram_transport,
        lookup: Callable[[str], AddressLookupReply] = build_address_lookup_reply,
    ) -> None:
        self.transport_factory = transport_factory
        self.lookup = lookup

    def deliver_batch(self, *, lookup_lane: bool, stopping: Callable[[], bool]) -> dict[str, int]:
        """在指定工作循环中领取一批到期任务。"""
        due = _due(timezone.now())
        due = due.filter(kind=Kind.LOOKUP) if lookup_lane else due.exclude(kind=Kind.LOOKUP)
        candidates = list(due.order_by("next_attempt_at", "pk").values_list("pk", flat=True)[:BATCH_SIZE])
        results = dict.fromkeys(RESULTS, 0)
        profiles: dict[str, tuple[SupportTransport, TelegramBotIdentity]] = {}
        for task_id in candidates:
            if stopping():
                break
            outcome = self._claim_and_deliver(task_id, profiles, stopping)
            results[outcome] += 1
        return results

    def _claim_and_deliver(
        self,
        task_id: int,
        profiles: dict[str, tuple[SupportTransport, TelegramBotIdentity]],
        stopping: Callable[[], bool],
    ) -> str:
        lease_id = uuid4()
        now = timezone.now()
        if not _due(now).filter(pk=task_id).update(lease_id=lease_id, lease_until=now + LEASE_DURATION):
            return "skipped"
        owned = PrivateSupportTask.objects.filter(pk=task_id, lease_id=lease_id, status=Status.PENDING)
        try:
            return self._deliver(owned, profiles, stopping)
        finally:
            owned.update(lease_id=None, lease_until=None)

    def _deliver(
        self,
        owned: QuerySet[PrivateSupportTask],
        profiles: dict[str, tuple[SupportTransport, TelegramBotIdentity]],
        stopping: Callable[[], bool],
    ) -> str:
        context = _context(owned)
        if isinstance(context, str) or stopping():
            return context if isinstance(context, str) else "skipped"
        task, admin_allowlist = context
        if task.attempts >= MAX_ATTEMPTS:
            return _retry_or_finish(owned, task, lookup_error=task.kind == Kind.LOOKUP and "address" in task.payload)
        token = task.bot.resolve_token()
        if not token:
            owned.update(next_attempt_at=timezone.now() + timedelta(seconds=BACKOFF[0]))
            return "deferred"
        if not _reserve(owned, task, admin_allowlist=admin_allowlist, new_attempt=True):
            return "skipped"
        try:
            if token not in profiles:
                transport = self.transport_factory(token)
                profiles[token] = transport, transport.get_me()
            transport, identity = profiles[token]
        except NETWORK_ERRORS as error:
            current = _context(owned, token)
            return current if isinstance(current, str) else _telegram_failure(owned, current[0], error)

        task = self._before_request(owned, token, identity.telegram_id, stopping)
        if isinstance(task, str):
            return task
        if task.kind == Kind.LOOKUP:
            return self._lookup(owned, task, token, transport, stopping)
        try:
            if task.kind == Kind.FORWARD:
                return self._forward(owned, task, token, transport, stopping)
            if task.kind == Kind.REPLY:
                transport.copy_message(
                    task.chat_id, task.actor_chat_id, task.source_message_id,
                    reply_to_message_id=task.target_message_id,
                )
            elif task.kind == Kind.NOTICE and isinstance(text := task.payload.get("text"), str) and text:
                transport.send_message(task.chat_id, text)
            else:
                return _finish(owned, task, Status.CANCELLED)
        except NETWORK_ERRORS as error:
            return _telegram_failure(owned, task, error)
        return _finish(owned, task, Status.SENT)

    @staticmethod
    def _before_request(
        owned: QuerySet[PrivateSupportTask],
        token: str,
        identity: int,
        stopping: Callable[[], bool],
        *,
        new_attempt: bool = False,
    ) -> PrivateSupportTask | str:
        if stopping():
            if not new_attempt:
                owned.filter(attempts__gt=0).update(attempts=F("attempts") - 1)
            return "skipped"
        context = _context(owned, token, identity)
        if isinstance(context, str):
            return context
        task, admin_allowlist = context
        if not _reserve(owned, task, admin_allowlist=admin_allowlist, new_attempt=new_attempt):
            return "skipped"
        return task

    def _forward(
        self,
        owned: QuerySet[PrivateSupportTask],
        task: PrivateSupportTask,
        token: str,
        transport: SupportTransport,
        stopping: Callable[[], bool],
    ) -> str:
        if task.header_message_id is None:
            header, markup = _header(task)
            header_id = transport.send_message_with_id(task.chat_id, header, markup)
            if not owned.update(header_message_id=header_id):
                return "skipped"
            task = self._before_request(owned, token, task.telegram_bot_id, stopping)
            if isinstance(task, str):
                return task
        copied_id = transport.copy_message(
            task.chat_id, task.actor_chat_id, task.source_message_id, reply_to_message_id=task.header_message_id,
        )
        return _finish(owned, task, Status.SENT, copied_id)

    def _lookup(
        self,
        owned: QuerySet[PrivateSupportTask],
        task: PrivateSupportTask,
        token: str,
        transport: SupportTransport,
        stopping: Callable[[], bool],
    ) -> str:
        reply = task.payload.get("rendered")
        if reply is None:
            address = task.payload.get("address")
            if not isinstance(address, str):
                return _finish(owned, task, Status.FAILED)
            try:
                reply = self.lookup(address)
            except NETWORK_ERRORS:
                return _retry_or_finish(owned, task, lookup_error=True)
            if not _rendered(owned, reply):
                return "skipped"
            task = self._before_request(owned, token, task.telegram_bot_id, stopping, new_attempt=True)
            if isinstance(task, str):
                return task
        entities = reply.get("entities")
        options = {"entities": entities} if entities else {}
        try:
            transport.send_message(task.chat_id, reply["text"], reply.get("reply_markup"), **options)
        except NETWORK_ERRORS as error:
            return _telegram_failure(owned, task, error)
        return _finish(owned, task, Status.SENT)
