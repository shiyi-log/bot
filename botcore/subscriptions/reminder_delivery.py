"""按私人提醒的计划时刻投递。每个触发点只允许一次外发尝试。"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import local
from urllib.error import HTTPError

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from botcore.bot.private_support_delivery import NETWORK_ERRORS
from botcore.bot.transport import (
    DEFAULT_RATE_LIMIT_SECONDS, TelegramBotAPITransport, TelegramCredentialsRejected,
    TelegramNetworkDisabled, TelegramReplyRejected, is_valid_update_id, telegram_bot_id_from_token,
)
from botcore.commerce.models import ShopOrder
from botcore.models import TelegramBot, TelegramBotUser
from botcore.modules import module_revision
from botcore.network import network_snapshot
from botcore.subscriptions import terms
from botcore.subscriptions.reminder_models import ReminderDelivery, ReminderPlan
from botcore.subscriptions.reminders import (
    MAX_POLL_GAP, apply_terms, consume_trigger, lock_account, owner_available, pending_terms, skip_history,
)


Status = ReminderDelivery.Status
MAX_BATCH = 100
_scheduler = local()


def reset_reminder_scheduler() -> None:
    """新工作线程、单次模式或停机恢复均从本次调度开始，不追补旧消息。"""
    _scheduler.previous = None


def _revision():
    enabled, version = network_snapshot()["telegram"]
    modules = module_revision("telegram", "subscriptions")
    return (version, modules) if enabled and modules else None


def _continuous(start: datetime, end: datetime) -> bool:
    return timedelta(0) <= end - start <= MAX_POLL_GAP


@dataclass
class _Tick:
    now: datetime
    start: datetime
    revision: tuple | None
    stopping: Callable[[], bool]
    last_dispatch: datetime | None = None

    def timely(self, at: datetime | None = None) -> bool:
        # 同批顺序投递可能持续多轮。按最近一次发起请求的时刻判断停顿，迟到回执不能续期。
        return _continuous(self.last_dispatch or self.now, at or timezone.now())

    def valid(self) -> bool:
        return self.revision is not None and not self.stopping() and self.revision == _revision() and self.timely()


def _tick(stopping: Callable[[], bool]) -> _Tick:
    previous = getattr(_scheduler, "previous", None)
    reset_reminder_scheduler()
    revision = _revision()
    now = timezone.now()
    # 恢复点前即便只错过一微秒也不补发。只有同一许可下的连续轮询才覆盖上一轮之后的时刻。
    start = now
    if (
        previous and revision is not None and previous.revision == revision
        and _continuous(previous.now, now)
    ):
        start = previous.now
    return _Tick(now, start, revision, stopping)


@transaction.atomic
def _switch(account_id, service_id, counts, poll_start):
    lock_account(account_id)
    apply_terms(account_id, service_id, timezone.now(), counts=counts, poll_start=poll_start)


def _current(plan: ReminderPlan, now: datetime) -> ShopOrder | None:
    term = terms.current_term(plan.account_id, plan.service_id, at=now)
    if not term or not term.reminder_limit:
        return None
    if term.subscription_starts_at <= plan.next_at:
        return term
    # 首次正常调度可跨越连续续订点。即使只有一微秒空档也不能跨期发送。
    continuous = terms.terms_for(plan.account_id, plan.service_id).filter(
        subscription_starts_at__lte=plan.next_at, subscription_expires_at=term.subscription_starts_at,
        reminder_limit__gt=0,
    ).exists()
    return term if continuous else None


def _recipient(plan: ReminderPlan, now: datetime) -> bool:
    account = plan.account
    if not owner_available(account, plan.service_id):
        return False
    retry_at = account.bot.private_support_retry_at
    if retry_at and retry_at > now:
        return False
    return TelegramBotUser.objects.filter(
        user_id=account.user_id, bot_id=account.bot_id, private_seen=True,
        private_telegram_bot_id=account.telegram_bot_id,
    ).exists()


@transaction.atomic
def _prepare(
    plan_id: int, account_id: int, service_id: int, tick: _Tick, *, counts: dict[str, int] | None = None,
) -> ReminderPlan | str | None:
    lock_account(account_id)
    now = timezone.now()
    apply_terms(account_id, service_id, now, counts=counts, poll_start=tick.start)
    plan = ReminderPlan.objects.select_related("account__user", "account__bot").filter(
        pk=plan_id, status=ReminderPlan.Status.ACTIVE, next_at__lte=tick.now,
    ).first()
    if plan is None:
        return Status.SKIPPED
    if plan.next_at < tick.start:
        skip_history(plan, before=tick.start, now=now, counts=counts)
        if plan.status != ReminderPlan.Status.ACTIVE or plan.next_at > tick.now:
            return None
    if not _current(plan, now):
        status = Status.EXPIRED
    elif not tick.valid() or not _recipient(plan, now):
        status = Status.MISSED
    else:
        return plan
    consume_trigger(plan, through=tick.now, status=status, now=now)
    return status


def _limit(bot: TelegramBot, error: HTTPError) -> None:
    retry = timezone.now() + timedelta(seconds=getattr(error, "retry_after", DEFAULT_RATE_LIMIT_SECONDS))
    TelegramBot.objects.filter(
        Q(private_support_retry_at=None) | Q(private_support_retry_at__lt=retry),
        pk=bot.pk, polling_generation=bot.polling_generation, token_ciphertext=bot.token_ciphertext,
        token_env_var=bot.token_env_var,
    ).update(private_support_retry_at=retry)


def _profile(plan: ReminderPlan, token: str, profiles: dict) -> TelegramBotAPITransport | None:
    if not token or telegram_bot_id_from_token(token) != plan.account.telegram_bot_id:
        return None
    if token not in profiles:
        # 同批共用身份核验结果，连接故障时不让同一令牌的超时阻塞后续机器人。
        profiles[token] = None
        try:
            transport = TelegramBotAPITransport(token, send_timeout=10)
            if transport.get_me().telegram_id != plan.account.telegram_bot_id:
                return None
            profiles[token] = transport
        except NETWORK_ERRORS as error:
            if isinstance(error, HTTPError) and error.code == 429:
                _limit(plan.account.bot, error)
            return None
    return profiles[token]


def _unchanged(current: ReminderPlan, original: ReminderPlan, token: str, tick: _Tick, now: datetime) -> bool:
    return (
        tick.valid() and _recipient(current, now)
        and current.account.bot.polling_generation == original.account.bot.polling_generation
        and current.account.bot.resolve_token() == token
        and current.account.user.telegram_id == original.account.user.telegram_id
    )


@transaction.atomic
def _reserve(original: ReminderPlan, tick: _Tick, token: str, ready: bool) -> ReminderDelivery | None:
    """网络预检后再次取锁。即使外发后崩溃，未知结果和下次触发时间也已共同提交。"""
    lock_account(original.account_id)
    now = timezone.now()
    apply_terms(original.account_id, original.service_id, now, poll_start=tick.start)
    plan = ReminderPlan.objects.select_related("account__user", "account__bot").filter(
        pk=original.pk, version=original.version, status=ReminderPlan.Status.ACTIVE, next_at=original.next_at,
    ).first()
    if plan is None:
        return None
    if not _current(plan, now):
        status = Status.EXPIRED
    elif not ready or not _unchanged(plan, original, token, tick, now):
        status = Status.MISSED
    else:
        status = Status.UNKNOWN
    return consume_trigger(plan, through=tick.now, status=status, now=now)


@transaction.atomic
def _permitted(
    original: ReminderPlan, token: str, tick: _Tick, *, dispatch_id: int | None = None,
) -> ShopOrder | None:
    lock_account(original.account_id)
    # 查额度期间也可能跨期。只允许在相同有效时段内完成复核，跨期时重新取一次。
    for _ in range(2):
        now = timezone.now()
        if pending_terms(now).filter(account_id=original.account_id, service_id=original.service_id).exists():
            apply_terms(original.account_id, original.service_id, now, poll_start=tick.start)
        current = ReminderPlan.objects.select_related("account__user", "account__bot").filter(
            pk=original.pk, version=original.version + 1,
        ).first()
        if not current or not _unchanged(current, original, token, tick, now):
            return None
        term = _current(original, now)
        if not term or not tick.timely():
            return None
        if timezone.now() >= term.subscription_expires_at:
            continue
        # 传输器的最后一次检查标记请求已发起。后续迟到或未知回执不应再占用下一期额度。
        if dispatch_id is not None and not ReminderDelivery.objects.filter(
            pk=dispatch_id, status=Status.UNKNOWN, reserved_version=current.version,
        ).update(reserved_version=None):
            return None
        return term
    return None


@transaction.atomic
def _renew_permission(
    plan: ReminderPlan, token: str, tick: _Tick, dispatch_id: int, previous: ShopOrder,
) -> ShopOrder | None:
    """仅在最终许可提交跨期、传输器尚未发起请求时，按原领取时间重新参与新期选择。"""
    lock_account(plan.account_id)
    now = timezone.now()
    term = _current(plan, now)
    if not term or not tick.timely():
        return None
    # 另一事务已结转降额时，原领取未参与排序，不能覆盖既有结果或额外发送。
    if term.reminder_limit < previous.reminder_limit and not pending_terms(now).filter(pk=term.pk).exists():
        return None
    if not ReminderDelivery.objects.filter(
        pk=dispatch_id, plan=plan, status=Status.UNKNOWN, reserved_version=None,
    ).update(reserved_version=plan.version + 1):
        return None
    return _permitted(plan, token, tick, dispatch_id=dispatch_id)


def record_acceptance(delivery_id: int, message_id: int) -> bool:
    """只用原投递编号关联迟到的受理回执，不重发也不修改后续时段。"""
    if not is_valid_update_id(message_id):
        return False
    return bool(ReminderDelivery.objects.filter(pk=delivery_id, status=Status.UNKNOWN).update(
        status=Status.SENT, accepted_at=timezone.now(), message_id=message_id, reserved_version=None,
    ))


def _deliver(plan: ReminderPlan, tick: _Tick, profiles: dict) -> str:
    token = plan.account.bot.resolve_token()
    text = plan.text
    transport = _profile(plan, token, profiles) if text and tick.valid() else None
    delivery = _reserve(plan, tick, token, transport is not None)
    if not delivery:
        return Status.SKIPPED
    if delivery.status != Status.UNKNOWN:
        return delivery.status

    def permit_dispatch() -> bool:
        term = _permitted(plan, token, tick, dispatch_id=delivery.pk)
        now = timezone.now()
        if term and now >= term.subscription_expires_at and tick.timely(now):
            term = _renew_permission(plan, token, tick, delivery.pk, term)
            now = timezone.now()
        # 最终许可事务提交也可能停顿。只在即将外发时记进展，拒绝或回执未知同样计入。
        if not term or now >= term.subscription_expires_at or not tick.timely(now):
            return False
        tick.last_dispatch = now
        return True

    try:
        transport.polling_permitted = permit_dispatch
        if not _permitted(plan, token, tick):
            raise TelegramNetworkDisabled()
        dispatched_at = timezone.now()
        message_id = transport.send_message_with_id(plan.account.user.telegram_id, f"【私人定时提醒】\n{text}")
    except TelegramNetworkDisabled:
        status = Status.MISSED if _current(plan, timezone.now()) else Status.EXPIRED
    except (TelegramReplyRejected, TelegramCredentialsRejected):
        status = Status.FAILED
    except HTTPError as error:
        if error.code == 429:
            _limit(plan.account.bot, error)
        status = Status.FAILED if 400 <= error.code < 500 else Status.UNKNOWN
    except NETWORK_ERRORS:
        # 异常可能含令牌、网址和私聊内容。任何不确定的发送结果都不能重试。
        status = Status.UNKNOWN
    else:
        # 未提供最终回调的传输器只能用调用开始时刻，不能覆盖更晚的实际发起时间。
        if tick.last_dispatch is None or tick.last_dispatch < dispatched_at:
            tick.last_dispatch = dispatched_at
        if record_acceptance(delivery.pk, message_id):
            return Status.SENT
        status = Status.UNKNOWN
    ReminderDelivery.objects.filter(pk=delivery.pk, status=Status.UNKNOWN).update(
        status=status, requested_at=None if status in (Status.MISSED, Status.EXPIRED) else delivery.requested_at,
        reserved_version=None,
    )
    return status


def _due_plans(tick: _Tick) -> Iterator[tuple[int, int, int]]:
    """按固定调度窗口取完准时计划，已处理的计划会移出查询结果，不能按偏移量翻页。"""
    due = ReminderPlan.objects.filter(
        status=ReminderPlan.Status.ACTIVE, next_at__lte=tick.now,
    ).values_list("pk", "account_id", "service_id")
    timely = due.filter(next_at__gte=tick.start).order_by("pk")
    page = list(timely[:MAX_BATCH])
    spare = MAX_BATCH - len(page)
    while page:
        yield from page
        if len(page) < MAX_BATCH or tick.stopping():
            break
        page = list(timely.filter(pk__gt=page[-1][0])[:MAX_BATCH])
    # 仅使用第一批的空余容量处理历史积压，不让停机积压阻塞正常调度。
    if spare and not tick.stopping():
        yield from list(due.filter(next_at__lt=tick.start).order_by("next_at", "pk")[:spare])


def deliver_reminder_batch(*, stopping: Callable[[], bool] = lambda: False) -> dict[str, int]:
    """常驻每秒调用。即使本秒无人到点，也按期切换新额度。"""
    counts = dict.fromkeys(Status.values, 0)
    tick = _tick(stopping)
    profiles = {}
    for account_id, service_id in list(pending_terms(tick.now).values_list("account_id", "service_id")[:MAX_BATCH]):
        if stopping():
            return counts
        _switch(account_id, service_id, counts, tick.start)
    for plan_id, account_id, service_id in _due_plans(tick):
        if stopping():
            return counts
        result = _prepare(plan_id, account_id, service_id, tick, counts=counts)
        if result is None:
            continue
        if isinstance(result, ReminderPlan):
            result = _deliver(result, tick, profiles)
        counts[result] += 1
    if not stopping():
        _scheduler.previous = tick
    return counts
