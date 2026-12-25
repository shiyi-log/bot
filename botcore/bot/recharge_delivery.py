"""将商城已入账的充值单发送到下单用户的私聊。"""

from collections.abc import Callable
from datetime import datetime, timedelta
from urllib.error import HTTPError
from uuid import uuid4

from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, QuerySet
from django.utils import timezone

from botcore.bot.private_support_delivery import (
    BACKOFF,
    BATCH_SIZE,
    CREDENTIAL_RECHECK_SECONDS,
    LEASE_DURATION,
    NETWORK_ERRORS,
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
from botcore.commerce.recharge_notifications import ShopRechargeNotification
from botcore.commerce.recharges import ShopRechargeRequest
from botcore.commerce.services import format_sun
from botcore.models import TelegramBot
from botcore.tron.address_lookup import TRONSCAN_URL
from botcore.tron.transaction_indexes import normalized_tx_id

Status = ShopRechargeNotification.Status
RECHECK_SECONDS = 3600


def _eligible_orders(now: datetime) -> QuerySet[ShopRechargeRequest]:
    # 关联条件放在 EXISTS 内，确保 MySQL 领取和预留时都是单条带条件的更新。
    return ShopRechargeRequest.objects.filter(
        Q(account__bot__private_support_retry_at__isnull=True) | Q(account__bot__private_support_retry_at__lte=now),
        pk=OuterRef("recharge_id"), status=ShopRechargeRequest.Status.CREDITED,
        expected_amount_sun__isnull=False, account__bot__enabled=True,
        account__bot__telegram_id=F("account__telegram_bot_id"),
        account__user__is_active=True, account__user__is_bot=False, account__user__telegram_id__gt=0,
    )


def _due(now: datetime) -> QuerySet[ShopRechargeNotification]:
    return ShopRechargeNotification.objects.filter(
        Exists(_eligible_orders(now)), status__in=(Status.PENDING, Status.SENDING), next_attempt_at__lte=now,
    )


def _retry(
    owned: QuerySet[ShopRechargeNotification], reason: str, delay: int, *, limited_bot: TelegramBot | None = None,
) -> str:
    next_attempt = timezone.now() + timedelta(seconds=delay)
    with transaction.atomic():
        if not owned.update(status=Status.PENDING, lease_id=None, next_attempt_at=next_attempt, last_error=reason):
            return "skipped"
        if limited_bot is not None:
            # 同一机器人上的客服、查链和到账消息共同遵守 Telegram 限流。
            TelegramBot.objects.filter(
                Q(private_support_retry_at__isnull=True) | Q(private_support_retry_at__lt=next_attempt),
                pk=limited_bot.pk, token_ciphertext=limited_bot.token_ciphertext,
                token_env_var=limited_bot.token_env_var,
            ).update(private_support_retry_at=next_attempt)
    return "retried"


def _failure(
    owned: QuerySet[ShopRechargeNotification], notice: ShopRechargeNotification, error: Exception,
) -> str:
    status = error.code if isinstance(error, HTTPError) else None
    if status == 429:
        delay = error.retry_after if isinstance(error, TelegramRateLimited) else DEFAULT_RATE_LIMIT_SECONDS
        return _retry(owned, "Telegram 限流", delay, limited_bot=notice.recharge.account.bot)
    if status == 401 or isinstance(error, TelegramCredentialsRejected):
        return _retry(owned, "机器人凭据不可用", CREDENTIAL_RECHECK_SECONDS)
    if isinstance(error, TelegramReplyRejected) or status in (400, 403):
        return _retry(owned, "Telegram 暂时无法投递到此私聊", RECHECK_SECONDS)
    # 只保存错误分类，异常原文可能包含带令牌的请求地址。
    delay = BACKOFF[notice.attempts - 1] if notice.attempts <= len(BACKOFF) else RECHECK_SECONDS
    return _retry(owned, "Telegram 请求失败或结果未知", delay)


def _send(transport: TelegramBotAPITransport, notice: ShopRechargeNotification) -> None:
    order = notice.recharge
    text = (
        f"✅充值到账\n\n充值订单号：{order.order_number}\n\n"
        f"💵到账金额：+{format_sun(order.amount_sun)} {order.currency}\n\n"
        f"💰入账后余额：{format_sun(notice.balance_sun)} {order.currency}\n\n"
        f"⏰入账时间：{timezone.localtime(order.credited_at):%Y-%m-%d %H:%M:%S}"
    )
    markup = None
    if tx_id := normalized_tx_id(order.tx_id):
        markup = {"inline_keyboard": [[{"text": "查询交易详情", "url": f"{TRONSCAN_URL}/transaction/{tx_id}"}]]}
    transport.send_message_with_id(order.account.user.telegram_id, text, markup)


def _pause_unsent(owned: QuerySet[ShopRechargeNotification]) -> str:
    # 只归还仍由本次持有的投递租约，不影响已入账的订单，也不消耗失败重试次数。
    owned.update(status=Status.PENDING, lease_id=None, next_attempt_at=timezone.now(), attempts=F("attempts") - 1)
    return "skipped"


def _deliver(
    notice_id: int, profiles: dict[str, TelegramBotAPITransport], stopping: Callable[[], bool],
) -> str:
    now = timezone.now()
    lease_id = uuid4()
    if not _due(now).filter(pk=notice_id).update(
        status=Status.SENDING, lease_id=lease_id, next_attempt_at=now + LEASE_DURATION, attempts=F("attempts") + 1,
    ):
        return "skipped"
    owned = ShopRechargeNotification.objects.filter(pk=notice_id, lease_id=lease_id, status=Status.SENDING)
    notice = owned.select_related("recharge__account__bot", "recharge__account__user").first()
    if notice is None:
        return "skipped"
    account = notice.recharge.account
    bot = account.bot
    token = bot.resolve_token()
    if not token or telegram_bot_id_from_token(token) != account.telegram_bot_id:
        return _retry(owned, "机器人身份或凭据已变更", CREDENTIAL_RECHECK_SECONDS)
    try:
        if token not in profiles:
            transport = TelegramBotAPITransport(token, send_timeout=10)
            if transport.get_me().telegram_id != account.telegram_bot_id:
                return _retry(owned, "Telegram 确认的机器人身份不匹配", CREDENTIAL_RECHECK_SECONDS)
            profiles[token] = transport
        now = timezone.now()
        # 发出请求前重新核对账户、启用状态、身份和凭据，预留成功后允许本次请求完成。
        current = _eligible_orders(now).filter(
            account=account, account__bot=bot, account__telegram_bot_id=account.telegram_bot_id,
            account__user__telegram_id=account.user.telegram_id,
            account__bot__token_ciphertext=bot.token_ciphertext, account__bot__token_env_var=bot.token_env_var,
        )
        if stopping():
            return _pause_unsent(owned)
        if (
            token != bot.resolve_token()
            or not owned.filter(Exists(current), next_attempt_at__gt=now).update(next_attempt_at=now + LEASE_DURATION)
        ):
            owned.update(status=Status.PENDING, lease_id=None, next_attempt_at=now)
            return "skipped"
        _send(profiles[token], notice)
    except TelegramNetworkDisabled:
        return _pause_unsent(owned)
    except NETWORK_ERRORS as error:
        return _failure(owned, notice, error)
    # 若进程在 Telegram 接收与此处落库之间中断，接管者可能重复发送同一个订单号。
    if owned.update(status=Status.SENT, lease_id=None, sent_at=timezone.now(), last_error=""):
        return "sent"
    return "skipped"


def deliver_recharge_batch(*, stopping: Callable[[], bool]) -> dict[str, int]:
    """每次只领取本批真正开始处理的通知，发送失败不影响余额或其他机器人。"""
    counts = {"sent": 0, "retried": 0, "skipped": 0}
    profiles: dict[str, TelegramBotAPITransport] = {}
    ids = list(_due(timezone.now()).order_by("next_attempt_at", "pk").values_list("pk", flat=True)[:BATCH_SIZE])
    for notice_id in ids:
        if stopping():
            break
        counts[_deliver(notice_id, profiles, stopping)] += 1
    return counts
