"""个人私聊与测试提醒。按本人授权延迟生成预览，仅在投递期内保留密文。"""

import json
from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import uuid4

from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, QuerySet
from django.utils import timezone

from botcore.crypto import decrypt_text, encrypt_text
from botcore.models import BarkBinding, BarkPersonalNotice, TelegramLoginAccount
from botcore.modules import disabled_modules, module_enabled
from botcore.network import network_enabled
from botcore.private_notices.models import NoticePreference
from botcore.private_notices.switches import allows
from botcore.services.bark import send_bark
from botcore.services.bark_content import content_owner, content_state
from botcore.services.bark_delivery import (
    BATCH_SIZE, LEASE_TIME, MAX_ATTEMPTS, RETRY_DELAYS, active_bindings, deliver,
)
from botcore.services.telegram_accounts import background_network_enabled
from botcore.tron.persistence import reserve_sqlite_write


NOTICE_LIFETIME = timedelta(minutes=15)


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


def queue_private_notice(
    *, account_id: int, telegram_user_id: int, message_id: int, received_at: datetime,
    preview: Callable[[str], str] | None = None,
) -> bool:
    now = timezone.now()
    if (
        not network_enabled("bark") or not background_network_enabled()
        or type(message_id) is not int or message_id <= 0 or timezone.is_naive(received_at)
        or not now - timedelta(minutes=5) < received_at <= now + timedelta(seconds=30)
        or not module_enabled("bark")
    ):
        return False
    # 与撤销和设置变更按相同顺序锁定。锁内只读取当前更新中的字段，不发起网络请求。
    with transaction.atomic():
        bindings = BarkBinding.objects.filter(private_account_id=account_id)
        reserve_sqlite_write(bindings, "enabled")
        binding = bindings.select_for_update().first()
        if not binding or not private_accounts().filter(
            pk=account_id, telegram_id=telegram_user_id, bark_binding=binding,
            bark_binding__private_since__lt=received_at, bark_binding__enabled_since__lt=received_at,
        ).exists():
            return False
        owner = content_owner(binding)
        if owner["owner_id"] != telegram_user_id:
            return False
        preference = NoticePreference.objects.select_for_update().filter(**owner).first() or NoticePreference(**owner)
        if not allows(preference.rules, "private", received_at):
            return False
        notice, created = BarkPersonalNotice.objects.get_or_create(
            binding=binding, message_id=message_id,
            defaults={"version": binding.version, "received_at": received_at, "next_attempt_at": now},
        )
        if not created or preview is None:
            return created
        state = content_state(binding, preference)
        if state.mode != "private" and state.since and received_at > state.since:
            body = preview(state.mode)
            if body:
                notice.private_preview = encrypt_text(json.dumps({
                    "device": binding.version.hex, "message": message_id, "revision": state.delivery_revision,
                    "mode": state.mode, "body": body,
                }, ensure_ascii=False))
                notice.save(update_fields=["private_preview"])
        return True


def _authorized_preview(
    notice: BarkPersonalNotice, binding: BarkBinding, preference: NoticePreference,
) -> str | None:
    """投递及每次重试重新确认披露范围，不能复用旧设备或其他消息的密文。"""
    state = content_state(binding, preference)
    if state.mode == "private" or not state.since or notice.received_at <= state.since:
        return None
    try:
        payload = json.loads(decrypt_text(notice.private_preview))
    except (ValueError, RecursionError):
        return None
    if (
        not isinstance(payload, dict) or payload.get("device") != binding.version.hex
        or payload.get("message") != notice.message_id or payload.get("mode") != state.mode
        or payload.get("revision") != state.delivery_revision or not isinstance(payload.get("body"), str)
    ):
        return None
    return payload["body"]


def _authorized_target(notice: BarkPersonalNotice, *, lock: bool = False) -> tuple[BarkBinding, str] | None:
    """网络暂停只影响本次请求，设备、账号和消息授权决定任务能否保留。"""
    def rows(queryset):
        return queryset.select_for_update() if lock else queryset

    binding = rows(active_bindings()).select_related("user").filter(
        pk=notice.binding_id, version=notice.version, enabled_since__lte=notice.received_at,
    ).first()
    if not binding:
        return None
    if notice.message_id is None:
        return binding, ""
    if not rows(private_accounts()).filter(
        bark_binding=binding, bark_binding__private_since__lt=notice.received_at,
    ).exists():
        return None
    owner = content_owner(binding)
    preference = rows(NoticePreference.objects).filter(**owner).first() or NoticePreference(**owner)
    if not allows(preference.rules, "private", notice.received_at):
        return None
    if notice.private_preview is None:
        return binding, ""
    preview = _authorized_preview(notice, binding, preference)
    return (binding, preview) if preview else None


def _push(notice: BarkPersonalNotice, send: Callable) -> str:
    if notice.received_at < timezone.now() - NOTICE_LIFETIME:
        return "cancelled"
    if notice.message_id is not None and not background_network_enabled():
        return "skipped"
    target = _authorized_target(notice)
    if not target:
        return "cancelled"
    binding, preview = target
    if notice.message_id is None:
        title, body = "🔔 Bark 测试通知", "个人设备推送正常。"
    else:
        moment = timezone.localtime(notice.received_at).strftime("%Y-%m-%d %H:%M:%S")
        title, body = "💬 Telegram 新私聊", f"你收到一条新的私聊消息。\n\n⏰收到时间：{moment}"
        if preview:
            if not BarkPersonalNotice.objects.filter(
                pk=notice.pk, lease_id=notice.lease_id,
                private_preview__isnull=False, next_attempt_at__gt=timezone.now(),
            ).exists():
                return "cancelled"
            body += "\n" + preview
    return deliver(binding, title=title, body=body, group="Telegram", attempts=notice.attempts, send=send)


@transaction.atomic
def _release_skipped(notice: BarkPersonalNotice, owned: QuerySet[BarkPersonalNotice]) -> str | None:
    # 领取后可能换绑、撤销或过期。与入队相同，先锁授权再凭原租约写回。
    reserve_sqlite_write(owned, "attempts")
    authorized = _authorized_target(notice, lock=True) is not None
    now = timezone.now()
    attempts = max(notice.attempts - 1, 0)
    if authorized and notice.received_at >= now - NOTICE_LIFETIME:
        updated = owned.update(attempts=attempts, lease_id=None, next_attempt_at=now)
        return "skipped" if updated else None
    updated = owned.update(attempts=attempts, lease_id=None, next_attempt_at=None, private_preview=None)
    return "cancelled" if updated else None


def deliver_personal_batch(*, stopping: Callable[[], bool], send: Callable = send_bark) -> dict[str, int]:
    results = dict.fromkeys(("sent", "retried", "cancelled", "failed", "skipped"), 0)
    disabled = disabled_modules()
    if "bark" in disabled or not network_enabled("bark"):
        return results
    due = BarkPersonalNotice.objects.filter(next_attempt_at__lte=timezone.now()).order_by("next_attempt_at", "pk")
    # 个人账号停用时只领取设备测试任务，保留私聊提醒及其剩余重试次数。
    if "accounts" in disabled or not network_enabled("telegram_account"):
        due = due.filter(message_id__isnull=True)
    for pk, message_id in list(due.values_list("pk", "message_id")[:BATCH_SIZE]):
        if stopping():
            break
        disabled = disabled_modules()
        if "bark" in disabled or not network_enabled("bark"):
            break
        if message_id is not None and ("accounts" in disabled or not network_enabled("telegram_account")):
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
            if notice.private_preview and retry_at >= notice.received_at + NOTICE_LIFETIME:
                outcome, retry_at = "cancelled", None
        elif outcome == "skipped":
            released = _release_skipped(notice, owned)
            if released:
                results[released] += 1
            continue
        # 只有仍需重试的任务保留短期密文，成功、撤销与永久失败都只留去重信息。
        changes = {"next_attempt_at": retry_at, "lease_id": None}
        if retry_at is None:
            changes["private_preview"] = None
        if owned.update(**changes):
            results[outcome] += 1
    return results


def prune_personal_notices() -> None:
    # 已完成的消息短期留存用于去重，超过接收窗口的旧消息不会再次入队。
    now = timezone.now()
    leased = Q(lease_id__isnull=False, next_attempt_at__gt=now)
    expired = BarkPersonalNotice.objects.filter(
        Q(received_at__lt=now - NOTICE_LIFETIME) | Q(next_attempt_at__isnull=True), private_preview__isnull=False,
    )
    # 停用网络时监督进程也会做清理。擦除过期内容，但不抢占正在发送的任务。
    expired.exclude(leased).update(private_preview=None, lease_id=None, next_attempt_at=None)
    expired.filter(leased).update(private_preview=None)
    BarkPersonalNotice.objects.filter(received_at__lt=now - timedelta(days=1)).exclude(leased).delete()
