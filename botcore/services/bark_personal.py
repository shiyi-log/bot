"""私聊与测试提醒。只接收必要的编号与时间，不接收消息对象或正文。"""

import os
from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import uuid4

from django.db.models import Exists, F, OuterRef
from django.utils import timezone

from botcore.models import BarkPersonalNotice, TelegramLoginAccount
from botcore.modules import disabled_modules, module_enabled
from botcore.private_notices.models import NoticePreference
from botcore.private_notices.switches import is_allowed
from botcore.services.bark import send_bark
from botcore.services.bark_delivery import (
    BATCH_SIZE, LEASE_TIME, MAX_ATTEMPTS, RETRY_DELAYS, active_bindings, deliver,
)


def private_accounts():
    muted = NoticePreference.objects.filter(
        bot_id=OuterRef("bot_id"), telegram_bot_id=OuterRef("telegram_bot_id"),
        owner_id=OuterRef("user__telegram_id"), rules__private="off",
    )
    bindings = active_bindings().filter(~Exists(muted), private_since__isnull=False)
    return TelegramLoginAccount.objects.filter(
        status=TelegramLoginAccount.Status.LOGGED_IN,
        telegram_id=F("bark_binding__user__telegram_id"),
        bark_binding__in=bindings,
    ).exclude(session_string="")


def queue_private_notice(*, account_id: int, telegram_user_id: int, message_id: int, received_at: datetime) -> bool:
    now = timezone.now()
    if (
        os.getenv("ENABLE_BARK_NETWORK") != "1" or os.getenv("ENABLE_TELEGRAM_ACCOUNT_NETWORK") != "1"
        or type(message_id) is not int or message_id <= 0 or timezone.is_naive(received_at)
        or not now - timedelta(minutes=5) < received_at <= now + timedelta(seconds=30)
        or not module_enabled("bark", "accounts")
    ):
        return False
    account = private_accounts().filter(
        pk=account_id, telegram_id=telegram_user_id,
        bark_binding__private_since__lt=received_at, bark_binding__enabled_since__lt=received_at,
    ).select_related("bark_binding").first()
    if not account:
        return False
    binding = account.bark_binding
    if not is_allowed(
        bot_id=binding.bot_id, telegram_bot_id=binding.telegram_bot_id, owner_id=telegram_user_id,
        category="private", observed_at=received_at,
    ):
        return False
    _, created = BarkPersonalNotice.objects.get_or_create(
        binding=binding, message_id=message_id,
        defaults={"version": binding.version, "received_at": received_at, "next_attempt_at": now},
    )
    return created


def _push(notice: BarkPersonalNotice, send: Callable) -> str:
    binding = active_bindings().select_related("user").filter(
        pk=notice.binding_id, version=notice.version, enabled_since__lte=notice.received_at,
    ).first()
    if not binding or notice.received_at < timezone.now() - timedelta(minutes=15):
        return "cancelled"
    if notice.message_id is None:
        title, body = "🔔 Bark 测试通知", "个人设备推送正常。"
    else:
        if (
            os.getenv("ENABLE_TELEGRAM_ACCOUNT_NETWORK") != "1"
            or not is_allowed(
                bot_id=binding.bot_id, telegram_bot_id=binding.telegram_bot_id, owner_id=binding.user.telegram_id,
                category="private", observed_at=notice.received_at,
            )
            or not private_accounts().filter(
                bark_binding=binding, bark_binding__private_since__lt=notice.received_at,
            ).exists()
        ):
            return "cancelled"
        moment = timezone.localtime(notice.received_at).strftime("%Y-%m-%d %H:%M:%S")
        title, body = "💬 Telegram 新私聊", f"你收到一条新的私聊消息。\n\n⏰收到时间：{moment}"
    return deliver(binding, title=title, body=body, group="Telegram", attempts=notice.attempts, send=send)


def deliver_personal_batch(*, stopping: Callable[[], bool], send: Callable = send_bark) -> dict[str, int]:
    results = dict.fromkeys(("sent", "retried", "cancelled", "failed"), 0)
    disabled = disabled_modules()
    if "bark" in disabled:
        return results
    due = BarkPersonalNotice.objects.filter(next_attempt_at__lte=timezone.now()).order_by("next_attempt_at", "pk")
    # 个人账号停用时只领取设备测试任务，保留私聊提醒及其剩余重试次数。
    if "accounts" in disabled:
        due = due.filter(message_id__isnull=True)
    for pk, message_id in list(due.values_list("pk", "message_id")[:BATCH_SIZE]):
        if stopping():
            break
        disabled = disabled_modules()
        if "bark" in disabled:
            break
        if message_id is not None and "accounts" in disabled:
            continue
        lease = uuid4()
        # 领取与预扣次数由同一条条件更新完成。崩溃后到期可接管，旧持有人不能覆盖新结果。
        if not due.filter(pk=pk).update(
            lease_id=lease, next_attempt_at=timezone.now() + LEASE_TIME, attempts=F("attempts") + 1,
        ):
            continue
        owned = BarkPersonalNotice.objects.filter(pk=pk, lease_id=lease)
        notice = owned.first()
        if not notice:
            continue
        outcome = "failed" if notice.attempts > MAX_ATTEMPTS else _push(notice, send)
        retry_at = None
        if outcome == "retried":
            retry_at = timezone.now() + timedelta(seconds=RETRY_DELAYS[notice.attempts - 1])
        if owned.update(next_attempt_at=retry_at, lease_id=None):
            results[outcome] += 1
    return results


def prune_personal_notices() -> None:
    # 已完成的消息短期留存用于去重，超过接收窗口的旧消息不会再次入队。
    now = timezone.now()
    BarkPersonalNotice.objects.filter(received_at__lt=now - timedelta(days=1)).exclude(
        lease_id__isnull=False, next_attempt_at__gt=now,
    ).delete()
