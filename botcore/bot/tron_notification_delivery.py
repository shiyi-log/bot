from collections.abc import Callable
from datetime import datetime, timedelta
from http.client import HTTPException
from typing import Protocol
from urllib.error import HTTPError
from uuid import UUID, uuid4

from django.db import transaction
from django.db.models import F, Q, QuerySet
from django.utils import timezone

from botcore.bot.transport import (
    DEFAULT_RATE_LIMIT_SECONDS,
    TelegramBotAPITransport,
    TelegramBotIdentity,
    TelegramCredentialsRejected,
    TelegramRateLimited,
    TelegramReplyRejected,
)
from botcore.models import TelegramBot, TronNotification

BATCH_SIZE = 50
LEASE_DURATION = timedelta(seconds=90)
RETRY_DELAYS = (30, 60, 120, 240)
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
CREDENTIAL_RECHECK_SECONDS = 300
RESULTS = ("sent", "failed", "cancelled", "retried", "deferred", "skipped")


class NotificationTransport(Protocol):
    def get_me(self) -> TelegramBotIdentity: ...

    def send_message(self, chat_id: int, text: str) -> None: ...


def _telegram_transport(token: str) -> NotificationTransport:
    return TelegramBotAPITransport(token, send_timeout=10)


def _due(now: datetime) -> QuerySet[TronNotification]:
    return TronNotification.objects.filter(
        Q(lease_until__isnull=True) | Q(lease_until__lte=now),
        status=TronNotification.Status.PENDING,
        next_attempt_at__lte=now,
    )


def _subscribed() -> Q:
    return Q(subscription__address__enabled=True, subscription__user__telegram_id__gt=0) & (
        Q(
            kind=TronNotification.Kind.TRANSFER,
            subscription__transfer_started_at__isnull=False,
            observed_at__gt=F("subscription__transfer_started_at"),
        )
        | Q(
            kind=TronNotification.Kind.RESOURCE,
            subscription__resource_started_at__isnull=False,
            observed_at__gt=F("subscription__resource_started_at"),
        )
    )


def _available_bot(now: datetime) -> Q:
    return Q(subscription__bot__enabled=True) & (
        Q(subscription__bot__tron_notification_retry_at__isnull=True)
        | Q(subscription__bot__tron_notification_retry_at__lte=now)
    )


def _finish(owned: QuerySet[TronNotification], status: TronNotification.Status) -> str:
    updated = owned.update(status=status, finished_at=timezone.now(), lease_id=None, lease_until=None)
    return status if updated else "skipped"


def _load_ready(owned: QuerySet[TronNotification]) -> tuple[TronNotification | None, str]:
    current = owned.filter(lease_until__gt=timezone.now())
    notification = current.filter(_subscribed()).select_related("subscription__bot", "subscription__user").first()
    if notification is None:
        status = _finish(current.exclude(_subscribed()), TronNotification.Status.CANCELLED)
        return None, status
    bot = notification.subscription.bot
    if not bot.enabled or (bot.tron_notification_retry_at and bot.tron_notification_retry_at > timezone.now()):
        return None, "deferred"
    if notification.attempts >= MAX_ATTEMPTS:
        return None, _finish(current, TronNotification.Status.FAILED)
    return notification, ""


def _defer_bot(
    owned: QuerySet[TronNotification],
    notification: TronNotification,
    retry_after: int,
) -> str:
    retry_at = timezone.now() + timedelta(seconds=retry_after)
    with transaction.atomic():
        TelegramBot.objects.filter(pk=notification.subscription.bot_id).filter(
            Q(tron_notification_retry_at__isnull=True) | Q(tron_notification_retry_at__lt=retry_at),
        ).update(tron_notification_retry_at=retry_at)
        updated = owned.update(next_attempt_at=retry_at, attempts=notification.attempts)
    return "deferred" if updated else "skipped"


def _handle_failure(
    error: Exception, owned: QuerySet[TronNotification], notification: TronNotification,
) -> str:
    if isinstance(error, TelegramRateLimited):
        return _defer_bot(owned, notification, error.retry_after)
    status = error.code if isinstance(error, HTTPError) else None
    if status == 429:
        return _defer_bot(owned, notification, DEFAULT_RATE_LIMIT_SECONDS)
    if status == 401 or isinstance(error, TelegramCredentialsRejected):
        return _defer_bot(owned, notification, CREDENTIAL_RECHECK_SECONDS)

    attempts = notification.attempts + 1
    terminal = isinstance(error, TelegramReplyRejected) or (
        status is not None and 400 <= status < 500 and status != 408
    )
    if terminal or attempts >= MAX_ATTEMPTS:
        updated = owned.update(
            attempts=attempts, status=TronNotification.Status.FAILED, finished_at=timezone.now(),
            lease_id=None, lease_until=None,
        )
        return "failed" if updated else "skipped"
    retry_at = timezone.now() + timedelta(seconds=RETRY_DELAYS[attempts - 1])
    updated = owned.update(attempts=attempts, next_attempt_at=retry_at)
    return "retried" if updated else "skipped"


REQUEST_ERRORS = (HTTPException, OSError, RuntimeError, ValueError)


class TronNotificationDelivery:
    def __init__(self, transport_factory: Callable[[str], NotificationTransport] = _telegram_transport) -> None:
        self.transport_factory = transport_factory

    def deliver_batch(self, *, stopping: Callable[[], bool]) -> dict[str, int]:
        """处理一批已到期通知，按结果返回计数。"""
        now = timezone.now()
        candidates = list(_due(now).filter(
            _available_bot(now) | ~_subscribed(),
        ).order_by("next_attempt_at", "pk").values_list("pk", flat=True)[:BATCH_SIZE])
        results = dict.fromkeys(RESULTS, 0)
        profiles: dict[str, tuple[NotificationTransport, TelegramBotIdentity]] = {}
        for notification_id in candidates:
            if stopping():
                break
            outcome = self._claim_and_deliver(notification_id, profiles, stopping)
            results[outcome] += 1
        return results

    def _claim_and_deliver(
        self,
        notification_id: int,
        profiles: dict[str, tuple[NotificationTransport, TelegramBotIdentity]],
        stopping: Callable[[], bool],
    ) -> str:
        now = timezone.now()
        lease_id = uuid4()
        if not _due(now).filter(pk=notification_id).update(lease_id=lease_id, lease_until=now + LEASE_DURATION):
            return "skipped"

        owned = TronNotification.objects.filter(
            pk=notification_id, lease_id=lease_id, status=TronNotification.Status.PENDING,
        )
        try:
            return self._deliver(owned, profiles, stopping)
        finally:
            owned.update(lease_id=None, lease_until=None)

    def _deliver(
        self,
        owned: QuerySet[TronNotification],
        profiles: dict[str, tuple[NotificationTransport, TelegramBotIdentity]],
        stopping: Callable[[], bool],
    ) -> str:
        notification, outcome = _load_ready(owned)
        if notification is None:
            return outcome
        token = notification.subscription.bot.resolve_token()
        if not token:
            owned.update(next_attempt_at=timezone.now() + timedelta(seconds=RETRY_DELAYS[0]))
            return "deferred"
        if stopping():
            return "skipped"
        try:
            if token not in profiles:
                transport = self.transport_factory(token)
                profiles[token] = transport, transport.get_me()
            transport, identity = profiles[token]
        except REQUEST_ERRORS as error:
            notification, outcome = _load_ready(owned)
            if notification is None:
                return outcome
            if notification.subscription.bot.resolve_token() != token:
                return "deferred"
            return _handle_failure(error, owned, notification)

        notification, outcome = _load_ready(owned)
        if notification is None:
            return outcome
        subscription = notification.subscription
        bot = subscription.bot
        if bot.resolve_token() != token:
            return "deferred"
        now = timezone.now()
        current_configuration = owned.filter(
            _subscribed(), _available_bot(now), lease_until__gt=now,
            subscription_id=subscription.pk,
            subscription__user__telegram_id=subscription.user.telegram_id,
            subscription__bot__token_ciphertext=bot.token_ciphertext,
            subscription__bot__token_env_var=bot.token_env_var,
        )
        if subscription.telegram_bot_id != identity.telegram_id:
            return _finish(
                current_configuration.filter(subscription__telegram_bot_id=subscription.telegram_bot_id),
                TronNotification.Status.CANCELLED,
            )
        if stopping():
            return "skipped"

        # 在发送前记录尝试次数，进程意外中断时仍能限制结果未知的重试。
        if not current_configuration.filter(
            subscription__telegram_bot_id=identity.telegram_id,
        ).update(lease_until=now + LEASE_DURATION, attempts=F("attempts") + 1):
            return "skipped"
        text = notification.text
        if subscription.remark:
            text = f"{text}\n地址备注：{subscription.remark}"
        try:
            transport.send_message(subscription.user.telegram_id, text)
        except REQUEST_ERRORS as error:
            return _handle_failure(error, owned, notification)
        return _finish(owned, TronNotification.Status.SENT)
