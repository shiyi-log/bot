"""按用户设置的 +888 地板价阈值采样，同一低价区间只提醒一次。"""

from collections.abc import Callable
from datetime import datetime, timedelta
from urllib.error import HTTPError
from uuid import uuid4

from django.db import transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from botcore.bot.price_888_quotes import alert_reply, usd_value
from botcore.bot.private_support_delivery import (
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
from botcore.models import Price888Watch, TelegramBot, TelegramUser
from botcore.network_health import request_generation
from botcore.services.fragment_prices import Listing, Market, MarketUnavailable, get_market

CHECK_INTERVAL = timedelta(seconds=60)


def _eligible(now: datetime, watch: Price888Watch | None = None) -> QuerySet[Price888Watch]:
    # 用 EXISTS 复核身份和凭据，让 MySQL 也能在同一条条件更新中检查租约和当前配置。
    bots = TelegramBot.objects.filter(
        Q(private_support_retry_at__isnull=True) | Q(private_support_retry_at__lte=now),
        pk=OuterRef("bot_id"), enabled=True, telegram_id=OuterRef("telegram_bot_id"),
    )
    users = TelegramUser.objects.filter(pk=OuterRef("user_id"), is_active=True, is_bot=False, telegram_id__gt=0)
    watches = Price888Watch.objects.filter(enabled=True)
    if watch is not None:
        bots = bots.filter(token_ciphertext=watch.bot.token_ciphertext, token_env_var=watch.bot.token_env_var)
        users = users.filter(telegram_id=watch.user.telegram_id)
        watches = watches.filter(
            pk=watch.pk, revision=watch.revision, bot_id=watch.bot_id,
            telegram_bot_id=watch.telegram_bot_id, user_id=watch.user_id,
        )
    return watches.filter(Exists(bots), Exists(users))


def _retry(owned: QuerySet[Price888Watch], delay: timedelta = CHECK_INTERVAL) -> str:
    updated = owned.update(lease_id=None, next_check_at=timezone.now() + delay)
    return "retried" if updated else "skipped"


def _failure(owned: QuerySet[Price888Watch], bot: TelegramBot, error: Exception) -> str:
    status = error.code if isinstance(error, HTTPError) else None
    if status == 429:
        seconds = error.retry_after if isinstance(error, TelegramRateLimited) else DEFAULT_RATE_LIMIT_SECONDS
        retry_at = timezone.now() + timedelta(seconds=seconds)
        with transaction.atomic():
            # 同一令牌下的所有私聊队列共用限流截止时间，旧请求不能缩短新退避。
            updated = owned.update(lease_id=None, next_check_at=retry_at)
            TelegramBot.objects.filter(
                Q(private_support_retry_at__isnull=True) | Q(private_support_retry_at__lt=retry_at),
                pk=bot.pk, telegram_id=bot.telegram_id, token_ciphertext=bot.token_ciphertext,
                token_env_var=bot.token_env_var,
            ).update(private_support_retry_at=retry_at)
        return "retried" if updated else "skipped"
    if status == 401 or isinstance(error, TelegramCredentialsRejected):
        return _retry(owned, timedelta(seconds=CREDENTIAL_RECHECK_SECONDS))
    if status in (400, 403) or isinstance(error, TelegramReplyRejected):
        return _retry(owned, timedelta(hours=1))
    return _retry(owned)


def _send(
    watch: Price888Watch, due: QuerySet[Price888Watch], listing: Listing, market: Market,
    transports: dict[str, TelegramBotAPITransport], stopping: Callable[[], bool],
) -> str:
    token = watch.bot.resolve_token()
    if not token or telegram_bot_id_from_token(token) != watch.telegram_bot_id:
        return _retry(due, timedelta(seconds=CREDENTIAL_RECHECK_SECONDS))

    # 只有命中且需要外发时才领取租约。进程中断后，下一轮到期检查会重新核对市场。
    lease = uuid4()
    if not due.update(lease_id=lease, next_check_at=timezone.now() + LEASE_DURATION):
        return "skipped"
    owned = Price888Watch.objects.filter(pk=watch.pk, revision=watch.revision, lease_id=lease)
    try:
        if token not in transports:
            transport = TelegramBotAPITransport(token, send_timeout=10)
            if transport.get_me().telegram_id != watch.telegram_bot_id:
                return _retry(owned, timedelta(seconds=CREDENTIAL_RECHECK_SECONDS))
            transports[token] = transport
        now = timezone.now()
        current = _eligible(now, watch).filter(lease_id=lease, next_check_at__gt=now)
        if (
            stopping() or token != watch.bot.resolve_token() or now >= market.fetched_at + CHECK_INTERVAL
            or not current.update(next_check_at=now + LEASE_DURATION)
        ):
            owned.update(lease_id=None, next_check_at=now)
            return "skipped"
        transports[token].send_message(**alert_reply(watch, listing, market))
    except TelegramNetworkDisabled:
        # 请求尚未发出，释放租约，重新开启后按新行情复核。
        owned.update(lease_id=None, next_check_at=timezone.now())
        return "skipped"
    except NETWORK_ERRORS as error:
        return _failure(owned, watch.bot, error)
    # Telegram 已接收但本地确认前中断，若下一轮仍命中则可能重复发送。
    updated = owned.update(lease_id=None, triggered=True, next_check_at=timezone.now() + CHECK_INTERVAL)
    return "sent" if updated else "skipped"


def _check(
    watch: Price888Watch, market: Market | None,
    transports: dict[str, TelegramBotAPITransport], stopping: Callable[[], bool],
) -> str:
    now = timezone.now()
    due = _eligible(now, watch).filter(next_check_at=watch.next_check_at, lease_id=watch.lease_id)
    listings = market.top(watch.no_four) if market else ()
    if not market or not listings:
        return _retry(due)
    floor = listings[0]
    price = floor.ton
    if watch.currency == Price888Watch.Currency.USD:
        if market.usd is None:
            return _retry(due)
        price = usd_value(floor.ton, market.usd)
    hit = price <= watch.threshold
    if hit and not watch.triggered:
        return _send(watch, due, floor, market, transports, stopping)
    # 只在看见有效的阈值上方报价时恢复提醒。缺报价或汇率时保留之前的状态。
    updated = due.update(triggered=hit, lease_id=None, next_check_at=now + CHECK_INTERVAL)
    return "observed" if updated else "skipped"


def deliver_price_888_batch(*, stopping: Callable[[], bool]) -> dict[str, int]:
    """一批到期订阅共用一次行情读取，各自确认结果，不在事务内做网络请求。"""
    counts = {"observed": 0, "sent": 0, "retried": 0, "skipped": 0}
    generation = None if stopping() else request_generation("price_888")
    if generation is None:
        return counts

    def paused() -> bool:
        # 即使读取行情时发生快速关停和重开，旧报价也不能触发新一轮提醒。
        return stopping() or request_generation("price_888") != generation

    started = timezone.now()
    watches = list(
        _eligible(started).filter(next_check_at__lte=started).select_related("bot", "user")
        .order_by("next_check_at", "pk")[:BATCH_SIZE]
    )
    if not watches:
        return counts
    try:
        market, _ = get_market()
    except MarketUnavailable:
        market = None
    transports: dict[str, TelegramBotAPITransport] = {}
    for watch in watches:
        if paused() or (market and timezone.now() >= market.fetched_at + CHECK_INTERVAL):
            break
        # 按到期时间升序处理，后续订阅也应等下一份行情。旧缓存不能触发新阈值或恢复提醒。
        if market and market.fetched_at < watch.next_check_at:
            break
        counts[_check(watch, market, transports, paused)] += 1
    return counts
