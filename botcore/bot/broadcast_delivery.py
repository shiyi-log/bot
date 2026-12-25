"""按机器人校验身份，逐个领取后台群发收件人。"""

from collections.abc import Callable
from datetime import datetime, timedelta
from urllib.error import HTTPError

from django.db import DatabaseError, transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from botcore.bot.broadcasts import PRIVATE_MODULE, audience
from botcore.bot.private_support_delivery import (
    BATCH_SIZE, CREDENTIAL_RECHECK_SECONDS, LEASE_DURATION, NETWORK_ERRORS,
)
from botcore.bot.transport import (
    DEFAULT_RATE_LIMIT_SECONDS,
    TelegramBotAPITransport,
    TelegramCredentialsRejected,
    TelegramNetworkDisabled,
    TelegramRateLimited,
    TelegramReplyRejected,
    telegram_bot_id_from_token,
)
from botcore.models import BroadcastDelivery, TelegramBot, TelegramBroadcast
from botcore.modules import module_revision
from botcore.tron.persistence import reserve_sqlite_write

Status = BroadcastDelivery.Status


def _ready(now: datetime) -> QuerySet[TelegramBroadcast]:
    return TelegramBroadcast.objects.filter(
        Q(retry_at__isnull=True) | Q(retry_at__lte=now),
        Q(bot__private_support_retry_at__isnull=True) | Q(bot__private_support_retry_at__lte=now),
        cancelled_at=None, bot__enabled=True,
    )


def _pending(now: datetime, *, include_private: bool) -> QuerySet[BroadcastDelivery]:
    ready = _ready(now)
    # 私聊模块暂停时先过滤再取一批，避免队首的单发占满名额而阻塞群发。
    if not include_private:
        ready = ready.filter(private_user_id__isnull=True)
    return BroadcastDelivery.objects.filter(
        Exists(ready.filter(pk=OuterRef("broadcast_id"))), status=Status.PENDING,
    )


@transaction.atomic
def _defer(
    job: TelegramBroadcast, error: Exception | None, sending: QuerySet[BroadcastDelivery] | None = None,
) -> str:
    # 只退回尚未尝试发送或 Telegram 明确未受理的请求。与取消操作按相同顺序锁定批次。
    reserve_sqlite_write(TelegramBroadcast.objects.filter(pk=job.pk), "retry_at")
    current = TelegramBroadcast.objects.select_for_update().filter(pk=job.pk).first()
    if current is None:
        return "skipped"
    limited = isinstance(error, HTTPError) and error.code == 429
    delay = CREDENTIAL_RECHECK_SECONDS
    if limited:
        delay = error.retry_after if isinstance(error, TelegramRateLimited) else DEFAULT_RATE_LIMIT_SECONDS
    retry = timezone.now() + timedelta(seconds=delay)
    if limited:
        # 与客服等私聊任务共用机器人的限流窗口，不缩短已有退避。
        TelegramBot.objects.filter(
            Q(private_support_retry_at=None) | Q(private_support_retry_at__lt=retry),
            pk=job.bot_id, token_ciphertext=job.bot.token_ciphertext, token_env_var=job.bot.token_env_var,
        ).update(private_support_retry_at=retry)
    if isinstance(error, DatabaseError) and sending is not None:
        # 发送前复核失败，取得批次锁后仍须持有原租约才能归还。
        sending = sending.filter(sending_until__gt=timezone.now())
    if current.cancelled_at:
        if sending is not None:
            sending.update(status=Status.CANCELLED, sending_until=None)
        return "cancelled"
    if isinstance(error, (TelegramNetworkDisabled, DatabaseError)):
        # 发送前的许可或模块复核失败，无须对整批执行凭据退避。
        if sending is not None:
            sending.update(status=Status.PENDING, sending_until=None)
        return "skipped"
    if current.retry_at is None or current.retry_at < retry:
        current.retry_at = retry
        current.save(update_fields=["retry_at"])
    if sending is not None:
        sending.update(status=Status.PENDING, sending_until=None)
    return "deferred"


def _deliver(
    row: BroadcastDelivery, profiles: dict[str, TelegramBotAPITransport], stopping: Callable[[], bool],
    private_revision: tuple[tuple[str, int], ...] | None,
) -> str:
    job = row.broadcast
    bot = job.bot
    if job.private_user_id is not None and (
        private_revision is None or module_revision(PRIVATE_MODULE) != private_revision
    ):
        return "skipped"
    if bot.telegram_id is None:
        # 令牌切换期间身份可能暂时为空，等待轮询重新确认，不能把旧批次永久取消。
        return _defer(job, None)
    if bot.telegram_id != job.telegram_bot_id:
        # 不把旧批次转交给替换后的机器人。
        return "cancelled" if job.deliveries.filter(
            status=Status.PENDING, pk=row.pk,
        ).update(status=Status.CANCELLED) else "skipped"
    token = bot.resolve_token()
    if not token or telegram_bot_id_from_token(token) != job.telegram_bot_id:
        return _defer(job, None)
    if token not in profiles:
        try:
            transport = TelegramBotAPITransport(token, send_timeout=10)
            if transport.get_me().telegram_id != job.telegram_bot_id:
                return _defer(job, None)
            profiles[token] = transport
        except NETWORK_ERRORS as error:
            return _defer(job, error)

    if stopping() or bot.resolve_token() != token:
        return "skipped"
    now = timezone.now()
    current = _ready(now).filter(
        pk=job.pk, bot_id=bot.pk, bot__telegram_id=job.telegram_bot_id, private_user_id=job.private_user_id,
        bot__token_ciphertext=bot.token_ciphertext, bot__token_env_var=bot.token_env_var,
    )
    # 所有跨表条件放在 EXISTS 内，确保 MySQL 也用一条条件更新完成领取。
    pending = BroadcastDelivery.objects.filter(
        Exists(current), pk=row.pk, status=Status.PENDING, broadcast=job, chat_id=row.chat_id,
    )
    eligible = audience(bot.pk, job.telegram_bot_id).filter(user__telegram_id=row.chat_id)
    if job.private_user_id is not None:
        if module_revision(PRIVATE_MODULE) != private_revision:
            return "skipped"
        # 同时验证本地目录记录与已确认的 Telegram 收件地址，禁止把单发改投其他人。
        eligible = eligible.filter(user_id=job.private_user_id)
    until = now + LEASE_DURATION
    if not pending.filter(Exists(eligible)).update(status=Status.SENDING, sending_until=until):
        return "cancelled" if pending.filter(~Exists(eligible)).update(status=Status.CANCELLED) else "skipped"

    sending = BroadcastDelivery.objects.filter(pk=row.pk, status=Status.SENDING, sending_until=until)
    try:
        paused = stopping() or (
            job.private_user_id is not None and module_revision(PRIVATE_MODULE) != private_revision
        )
    except DatabaseError as error:
        # 仅此处能确认尚未调用发送。归还后让工作线程按原有策略报告并退避。
        _defer(job, error, sending)
        raise
    if paused:
        return _defer(job, TelegramNetworkDisabled(), sending)
    try:
        profiles[token].send_message_with_id(row.chat_id, job.text)
        outcome = Status.SENT
    except NETWORK_ERRORS as error:
        code = error.code if isinstance(error, HTTPError) else None
        if code in (429, 401) or isinstance(error, (TelegramCredentialsRejected, TelegramNetworkDisabled)):
            return _defer(job, error, sending)
        if isinstance(error, TelegramReplyRejected) or code in (400, 403):
            outcome = Status.FAILED
        else:
            # 超时或响应损坏无法证明 Telegram 未收到，不自动重发。
            outcome = Status.UNKNOWN
    return outcome if sending.update(status=outcome, sending_until=None) else "skipped"


def deliver_broadcast_batch(*, stopping: Callable[[], bool]) -> dict[str, int]:
    counts = dict.fromkeys(("sent", "failed", "unknown", "deferred", "skipped", "cancelled"), 0)
    now = timezone.now()
    # 进程可能在 Telegram 接收后、结果落库前中断。过期行只做归档，不能重新领取。
    counts["unknown"] = BroadcastDelivery.objects.filter(
        status=Status.SENDING, sending_until__lte=now,
    ).update(status=Status.UNKNOWN, sending_until=None)
    profiles: dict[str, TelegramBotAPITransport] = {}
    paused = set()
    # 单发和群发共用工作线程。单发重开时，旧轮次不可继续领取，也不能阻塞普通群发。
    private_revision = module_revision(PRIVATE_MODULE)
    candidates = _pending(now, include_private=private_revision is not None)
    rows = candidates.select_related("broadcast__bot").order_by("pk")[:BATCH_SIZE]
    for row in rows:
        if stopping():
            break
        if row.broadcast.bot_id in paused:
            continue
        outcome = _deliver(row, profiles, stopping, private_revision)
        counts[outcome] += 1
        if outcome == "deferred":
            paused.add(row.broadcast.bot_id)
    return counts
