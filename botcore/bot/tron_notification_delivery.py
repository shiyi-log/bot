from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from http.client import HTTPException
from typing import TYPE_CHECKING, Any, Literal, Protocol
from urllib.error import HTTPError
from uuid import uuid4

from django.db.models import F, FilteredRelation, Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from botcore.bot.log_identity import telegram_log_identity
from botcore.bot.transport import (
    DEFAULT_RATE_LIMIT_SECONDS,
    TelegramBotAPITransport,
    TelegramBotIdentity,
    TelegramCredentialsRejected,
    TelegramNetworkDisabled,
    TelegramRateLimited,
    TelegramReplyRejected,
)
from botcore.bot.tron_notification_messages import notification_message
from botcore.models import TelegramBot, TronAlert, TronNotification, TronSubscription
from botcore.private_notices.switches import allows, load_rules
from botcore.runtime_logging import RuntimeEventSink, RuntimeWarningLimiter, runtime_error_fields
from botcore.tron.notification_events import FREEZE_ALERT_TYPES, freeze_subscribed
from botcore.tron.redis_store import TronRedisUnavailable, get_tron_store

if TYPE_CHECKING:
    from botcore.bot.tron_notification_messages import _Message
    from botcore.tron.redis_store import TronRedisStore, TronRedisTransaction

BATCH_SIZE = 50
LEASE_DURATION = timedelta(seconds=90)
RETRY_DELAYS = (30, 60, 120, 240)
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
CREDENTIAL_RECHECK_SECONDS = 300
PAUSED_RECHECK_SECONDS = 2
RESULTS = ("sent", "failed", "cancelled", "retried", "deferred", "skipped")
REQUEST_ERRORS = (HTTPException, OSError, RuntimeError, ValueError)
_ALERT_CATEGORIES = {
    TronAlert.Type.RESOURCE_CHANGED: "resource",
    TronAlert.Type.AUTHORIZATION_CHANGED: "authorization",
    TronAlert.Type.PERMISSION_CHANGED: "permission",
    TronAlert.Type.TRC10_TRANSFER: "trc10",
}


class NotificationTransport(Protocol):
    def get_me(self) -> TelegramBotIdentity: ...

    def send_message(
        self, chat_id: int, text: str, *, reply_markup: dict[str, Any] | None = None,
        entities: list[dict[str, Any]] | None = None,
    ) -> None: ...


def _telegram_transport(token: str) -> NotificationTransport:
    return TelegramBotAPITransport(token, send_timeout=10)


def _moment(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _finish(status: TronNotification.Status, now: datetime) -> dict[str, Any]:
    return {"status": status, "finished_at": now.isoformat(), "lease_id": None, "lease_until": None}


@dataclass(frozen=True)
class _Lease:
    notification_id: int
    lease_id: str
    collection = "notifications"

    def read(self, txn: TronRedisTransaction) -> dict[str, Any] | None:
        current = txn.get(self.collection, self.notification_id)
        if (
            current
            and current["status"] == TronNotification.Status.PENDING
            and current["lease_id"] == self.lease_id
        ):
            return current
        return None

    def save(self, txn: TronRedisTransaction, record: dict[str, Any], **fields: Any) -> None:
        txn.put(self.collection, self.notification_id, {**record, **fields})


@dataclass(frozen=True)
class _ReadyNotice:
    record: dict[str, Any]
    bot: TelegramBot
    telegram_bot_id: int
    chat_id: int
    recipient: str | None
    render: Callable[[TronRedisTransaction], _Message | None]


def _bot_retry_at(txn: TronRedisTransaction, bot: TelegramBot) -> datetime | None:
    retry = txn.get("notification_bot_retry", bot.pk)
    # 兼容切换前已写入 SQLite 的机器人退避时间。
    timestamps = (bot.tron_notification_retry_at, _moment(retry["retry_at"]) if retry else None)
    return max((value for value in timestamps if value is not None), default=None)


def _subscribed(record: dict[str, Any], subscription: TronSubscription) -> bool:
    if not subscription.address.enabled or subscription.user.telegram_id <= 0:
        return False
    observed_at = _moment(record["observed_at"])
    if observed_at is None or timezone.is_naive(observed_at):
        return False
    if record.get("alert_type") in FREEZE_ALERT_TYPES:
        if (
            record["kind"] != TronNotification.Kind.RESOURCE
            or type(record.get("source_id")) is not int or record["source_id"] <= 0
            or not freeze_subscribed(subscription, observed_at)
            or not subscription.user.is_active or subscription.user.is_bot
            or subscription.telegram_bot_id != subscription.bot.telegram_id
        ):
            return False
        category = "usdt_freeze"
    elif record["kind"] == TronNotification.Kind.TRANSFER:
        if subscription.transfer_started_at is None or observed_at <= subscription.transfer_started_at:
            return False
        category = "transfer"
    elif record["kind"] == TronNotification.Kind.RESOURCE:
        if subscription.resource_started_at is None or observed_at <= subscription.resource_started_at:
            return False
        # 早期队列里尚未区分链上告警的资源消息，按资源变动处理。
        alert_type = record.get("alert_type")
        category = _ALERT_CATEGORIES.get(alert_type, "resource") if isinstance(alert_type, str) else "resource"
    else:
        return False
    # 一次复核使用同一份规则过滤主段、附加段和交易资源明细。重试及发送前均会重新取订阅实例。
    if not hasattr(subscription, "notice_rules"):
        subscription.notice_rules = load_rules(
            subscription.bot_id, subscription.telegram_bot_id, subscription.user.telegram_id,
        )
    return allows(subscription.notice_rules, category, observed_at)


def active_parts(record: dict[str, Any], subscription: TronSubscription) -> list[dict[str, Any]]:
    parts = [record]
    for part in record.get("tx_parts", ()):
        parts.append({**part, "observed_at": record["observed_at"]})
    # 冻结提醒必须单独核验提案状态，不能通过交易分段的历史正文兜底发送。
    if len(parts) > 1:
        parts = [part for part in parts if part.get("alert_type") not in FREEZE_ALERT_TYPES]
    return [part for part in parts if _subscribed(part, subscription)]


def _load_source(txn: TronRedisTransaction, current: dict[str, Any]) -> dict[str, Any] | None:
    if current["kind"] == TronNotification.Kind.RESOURCE and "alert_type" in current:
        return txn.get("alerts", current["source_id"])
    if current["kind"] != TronNotification.Kind.TRANSFER or "daily_totals" not in current:
        return None
    source = txn.get("events", current["source_id"])
    ids = current.get("asset_event_ids")
    if (
        source and isinstance(ids, list) and ids and ids[0] == current["source_id"]
        and all(type(pk) is int and pk > 0 for pk in ids) and len(set(ids)) == len(ids)
    ):
        source = {**source, "asset_events": [txn.get("events", pk) for pk in ids[1:]]}
    return source


def notification_source(txn: TronRedisTransaction, record: dict[str, Any], subscription: TronSubscription):
    """两个推送渠道共用同一笔交易的来源，发送时只组装仍在监听的段落。"""
    if record.get("tx_parts"):
        return {"parts": [(part, _load_source(txn, part)) for part in active_parts(record, subscription)]}
    return _load_source(txn, record)


def _private_notice(
    txn: TronRedisTransaction, record: dict[str, Any], with_recipient: bool,
) -> _ReadyNotice | None:
    subscriptions = TronSubscription.objects.select_related("bot", "address", "user")
    if with_recipient:
        # 沿用成员列表的资料优先级。该机器人见过的空昵称不能被其他机器人的资料覆盖。
        subscriptions = subscriptions.annotate(
            profile=FilteredRelation("user__bots", condition=Q(user__bots__bot_id=F("bot_id"))),
        ).annotate(
            recipient_first_name=Coalesce("profile__first_name", "user__first_name"),
            recipient_last_name=Coalesce("profile__last_name", "user__last_name"),
            recipient_username=Coalesce("profile__username", "user__username"),
        )
    subscription = subscriptions.filter(pk=record["subscription_id"]).first()
    if subscription is None or not active_parts(record, subscription):
        return None
    recipient = None
    if with_recipient:
        recipient = telegram_log_identity({
            "first_name": subscription.recipient_first_name,
            "last_name": subscription.recipient_last_name,
            "username": subscription.recipient_username,
        }, fallback=f"本地用户 #{subscription.user_id}")
    return _ReadyNotice(
        record, subscription.bot, subscription.telegram_bot_id, subscription.user.telegram_id, recipient,
        lambda current: notification_message(record, subscription, notification_source(current, record, subscription)),
    )


def _ready(
    txn: TronRedisTransaction, lease: _Lease, now: datetime,
    load_notice: Callable[[TronRedisTransaction, dict[str, Any], bool], _ReadyNotice | None],
    *, merging_backoff: bool = False, with_recipient: bool = False,
) -> tuple[_ReadyNotice | None, str]:
    record = lease.read(txn)
    lease_until = _moment(record["lease_until"]) if record is not None else None
    if record is None or lease_until is None or lease_until <= now:
        return None, "skipped"
    notice = load_notice(txn, record, with_recipient)
    if notice is None:
        lease.save(txn, record, **_finish(TronNotification.Status.CANCELLED, now))
        return None, "cancelled"
    bot = notice.bot
    retry_at = _bot_retry_at(txn, bot)
    if not bot.enabled or (not merging_backoff and retry_at is not None and retry_at > now):
        next_attempt = max(retry_at or now, now + timedelta(seconds=PAUSED_RECHECK_SECONDS))
        lease.save(txn, record, next_attempt_at=next_attempt.isoformat())
        return None, "deferred"
    if record["attempts"] >= MAX_ATTEMPTS:
        lease.save(txn, record, **_finish(TronNotification.Status.FAILED, now))
        return None, "failed"
    return notice, ""


def _bot_retry_delay(error: Exception) -> int | None:
    if isinstance(error, TelegramRateLimited):
        return error.retry_after
    if isinstance(error, HTTPError) and error.code == 429:
        return DEFAULT_RATE_LIMIT_SECONDS
    if isinstance(error, TelegramCredentialsRejected) or (isinstance(error, HTTPError) and error.code == 401):
        return CREDENTIAL_RECHECK_SECONDS
    return None


def _handle_failure(
    txn: TronRedisTransaction, lease: _Lease, error: Exception, *, bot_id: int, attempts_before_request: int,
) -> str:
    """处理请求失败对通知重试预算的影响。

    attempts_before_request 是本次请求前已计入预算的次数。身份查询不预留次数，发送前预留一次，
    使进程中断后仍可限制重试。机器人级退避保留请求前的次数，归还可能已有的发送预留。
    其余失败计入本次请求，按累积次数决定重试间隔或是否终止投递。
    """
    current = lease.read(txn)
    if current is None:
        return "skipped"
    if isinstance(error, TelegramNetworkDisabled):
        # 传输层已确认这次请求没有发出。只归还自己租约预留的次数，保留原始到期时间。
        lease.save(txn, current, attempts=attempts_before_request)
        return "skipped"
    now = timezone.now()
    status = error.code if isinstance(error, HTTPError) else None
    retry_after = _bot_retry_delay(error)
    if retry_after is not None:
        retry_at = now + timedelta(seconds=retry_after)
        previous = txn.get("notification_bot_retry", bot_id)
        if previous is not None:
            retry_at = max(retry_at, datetime.fromisoformat(previous["retry_at"]))
        txn.put("notification_bot_retry", bot_id, {"retry_at": retry_at.isoformat()})
        lease.save(txn, current, attempts=attempts_before_request, next_attempt_at=retry_at.isoformat())
        return "deferred"
    attempts = attempts_before_request + 1
    terminal = isinstance(error, TelegramReplyRejected) or (
        status is not None and 400 <= status < 500 and status != 408
    )
    if terminal or attempts >= MAX_ATTEMPTS:
        lease.save(txn, current, attempts=attempts, **_finish(TronNotification.Status.FAILED, now))
        return "failed"
    retry_at = now + timedelta(seconds=RETRY_DELAYS[attempts - 1])
    lease.save(txn, current, attempts=attempts, next_attempt_at=retry_at.isoformat())
    return "retried"


class TronNotificationDelivery:
    lease_type = _Lease
    load_notice = staticmethod(_private_notice)

    @staticmethod
    def due_ids(store: TronRedisStore) -> list[int]:
        return store.due_notifications(timezone.now(), BATCH_SIZE)

    def __init__(
        self, transport_factory: Callable[[str], NotificationTransport] = _telegram_transport,
        *, store: TronRedisStore | None = None, emit: RuntimeEventSink | None = None,
    ) -> None:
        self.transport_factory = transport_factory
        self._store = store
        self._emit = emit
        self._warnings = RuntimeWarningLimiter()

    def _report_request_failure(
        self, lease: _Lease, error: Exception, *, bot_id: int, outcome: str, stage: Literal["identity", "send"],
        recipient: str | None = None, notice_event: str | None = None,
    ) -> None:
        if self._emit is None or outcome not in {"failed", "retried", "deferred"}:
            return
        fields = runtime_error_fields(error)
        if recipient is not None:
            fields.update(recipient=recipient, notice_event=notice_event)
        if isinstance(error, TelegramReplyRejected):
            fields["http_status"] = error.status_code
        elif isinstance(error, TelegramCredentialsRejected):
            fields["http_status"] = 401
        if (outcome != "failed" or stage == "identity") and not self._warnings.permits(
            stage, bot_id, outcome, fields["error_type"], fields.get("http_status"),
        ):
            return
        message = "Telegram 机器人身份验证失败。" if stage == "identity" else "Telegram 通知发送失败。"
        self._emit(
            "ERROR" if outcome == "failed" else "WARNING",
            f"tron.delivery_{stage}_failed", message,
            bot_id=bot_id, notification_id=lease.notification_id, outcome=outcome, **fields,
        )

    def deliver_batch(
        self, *, stopping: Callable[[], bool], progress: Callable[[dict[str, int]], None] | None = None,
    ) -> dict[str, int]:
        """领取 Redis 待发通知，并在 Telegram 请求前复核数据库中的配置。"""
        store = self._store if self._store is not None else get_tron_store()
        candidates = self.due_ids(store)
        results = dict.fromkeys(RESULTS, 0)
        profiles: dict[str, tuple[NotificationTransport, TelegramBotIdentity]] = {}
        for notification_id in candidates:
            if stopping():
                break
            outcome = self._claim_and_deliver(store, notification_id, profiles, stopping)
            results[outcome] += 1
            if progress is not None:
                # 完成单条的租约处理后再报告进度，避免 Redis 事务重放时反复写入心跳。
                progress(results)
        return results

    def _claim_and_deliver(
        self, store: TronRedisStore, notification_id: int,
        profiles: dict[str, tuple[NotificationTransport, TelegramBotIdentity]],
        stopping: Callable[[], bool],
    ) -> str:
        lease = self.lease_type(notification_id, str(uuid4()))

        def claim(txn):
            now = timezone.now()
            record = txn.get(lease.collection, notification_id)
            if not record or record["status"] != TronNotification.Status.PENDING:
                return False
            lease_until = _moment(record["lease_until"])
            next_attempt_at = datetime.fromisoformat(record["next_attempt_at"])
            if next_attempt_at > now or (lease_until is not None and lease_until > now):
                return False
            lease.save(txn, record, lease_id=lease.lease_id, lease_until=(now + LEASE_DURATION).isoformat())
            return True

        if not store.atomic(claim):
            return "skipped"

        def release(txn):
            current = lease.read(txn)
            if current is not None:
                lease.save(txn, current, lease_id=None, lease_until=None)

        try:
            outcome = self._deliver(store, lease, profiles, stopping)
        except BaseException:
            # Redis 不可用时租约会自然过期，保留原始投递异常以供诊断。
            with suppress(TronRedisUnavailable):
                store.atomic(release)
            raise
        store.atomic(release)
        return outcome

    def _deliver(
        self, store: TronRedisStore, lease: _Lease,
        profiles: dict[str, tuple[NotificationTransport, TelegramBotIdentity]],
        stopping: Callable[[], bool],
    ) -> str:
        notice, outcome = store.atomic(lambda txn: _ready(txn, lease, timezone.now(), self.load_notice))
        if notice is None:
            return outcome
        token = notice.bot.resolve_token()
        if not token:
            def defer(txn):
                current = lease.read(txn)
                if current is None:
                    return "skipped"
                next_attempt = timezone.now() + timedelta(seconds=RETRY_DELAYS[0])
                lease.save(txn, current, next_attempt_at=next_attempt.isoformat())
                return "deferred"

            return store.atomic(defer)
        if stopping():
            return "skipped"
        try:
            if token not in profiles:
                transport = self.transport_factory(token)
                profiles[token] = transport, transport.get_me()
            transport, identity = profiles[token]
        except TelegramNetworkDisabled:
            # 身份查询不预扣发送次数，外层会释放当前租约。
            return "skipped"
        except REQUEST_ERRORS as error:
            def handle_profile_failure(txn) -> tuple[str, int | None]:
                # 并发身份请求可能已写入较短的退避，复核租约和配置后仍需合并本次期限。
                renewed, outcome = _ready(
                    txn, lease, timezone.now(), self.load_notice, merging_backoff=_bot_retry_delay(error) is not None,
                )
                if renewed is None:
                    return outcome, None
                if renewed.bot.resolve_token() != token:
                    return "deferred", None
                outcome = _handle_failure(
                    txn, lease, error, bot_id=renewed.bot.pk, attempts_before_request=renewed.record["attempts"],
                )
                return outcome, renewed.bot.pk

            outcome, bot_id = store.atomic(handle_profile_failure)
            if bot_id is not None:
                self._report_request_failure(lease, error, bot_id=bot_id, outcome=outcome, stage="identity")
            return outcome

        def reserve(txn):
            now = timezone.now()
            renewed, outcome = _ready(txn, lease, now, self.load_notice, with_recipient=self._emit is not None)
            if renewed is None:
                return None, outcome
            current = renewed.record
            if renewed.bot.resolve_token() != token:
                return None, "deferred"
            if renewed.telegram_bot_id != identity.telegram_id:
                lease.save(txn, current, **_finish(TronNotification.Status.CANCELLED, now))
                return None, "cancelled"
            if stopping():
                return None, "skipped"
            message = renewed.render(txn)
            if message is None:
                lease.save(txn, current, **_finish(TronNotification.Status.CANCELLED, now))
                return None, "cancelled"
            # 发送前记录尝试次数，避免进程崩溃后无限重试结果未知的请求。
            lease.save(txn, current, lease_until=(now + LEASE_DURATION).isoformat(), attempts=current["attempts"] + 1)
            return (renewed, message), ""

        reserved, outcome = store.atomic(reserve)
        if reserved is None:
            return outcome
        notice, message = reserved
        record, recipient = notice.record, notice.recipient
        try:
            transport.send_message(notice.chat_id, message.text, **message.options)
        except REQUEST_ERRORS as error:
            outcome = store.atomic(lambda txn: _handle_failure(
                txn, lease, error, bot_id=notice.bot.pk, attempts_before_request=record["attempts"],
            ))
            self._report_request_failure(
                lease, error, bot_id=notice.bot.pk, outcome=outcome, stage="send",
                recipient=recipient, notice_event=message.event_label,
            )
            return outcome

        def sent(txn):
            current = lease.read(txn)
            if current is None:
                return "skipped"
            lease.save(txn, current, **_finish(TronNotification.Status.SENT, timezone.now()))
            return "sent"

        outcome = store.atomic(sent)
        # 提交确认后才输出一次，避免 Redis 重试或租约被接管时误报。
        if outcome == "sent" and self._emit is not None:
            self._emit(
                "INFO", "tron.delivery_sent", "TRON 通知已发送。",
                bot_id=notice.bot.pk, notification_id=lease.notification_id,
                recipient=recipient, notice_event=message.event_label,
            )
        return outcome
