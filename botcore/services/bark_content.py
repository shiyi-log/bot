"""个人 Bark 消息内容授权。后台可以收窄范围，扩大范围必须由本人确认。"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from django.db.models import QuerySet
from django.utils import timezone
from django.utils.crypto import salted_hmac

from botcore.models import BarkBinding, BarkPersonalNotice
from botcore.private_notices.models import NoticeChannel, NoticePreference


CONTENT_ACTIONS = frozenset({"content", "c_private", "c_summary", "c_full", "ok_summary", "ok_full", "c_cancel"})
CONTENT_MODES = (NoticeChannel.Mode.PRIVATE, NoticeChannel.Mode.SUMMARY, NoticeChannel.Mode.FULL)


@dataclass(frozen=True)
class ContentState:
    mode: str
    pending: str
    revision: str
    delivery_revision: str
    since: datetime | None


def content_owner(binding: BarkBinding) -> dict[str, int]:
    return {
        "bot_id": binding.bot_id, "telegram_bot_id": binding.telegram_bot_id, "owner_id": binding.user.telegram_id,
    }


def _utc(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat(timespec="microseconds") if value is not None else None


def _revision(binding: BarkBinding, version: str) -> str:
    # 即使还没有偏好记录，菜单也必须绑定当前设备，换绑后不能沿用旧按钮。
    return salted_hmac(
        "botcore.bark.content", f"{binding.version.hex}:{_utc(binding.private_since)}:{version}", algorithm="sha256",
    ).hexdigest()[:32]


def content_state(binding: BarkBinding, preference: NoticePreference | None = None) -> ContentState:
    """旧绑定、旧设备的选择和不完整记录均回落到仅提示时间。只读时不创建偏好。"""
    if preference is None:
        preference = NoticePreference.objects.filter(**content_owner(binding)).first()
    rules = preference.rules if preference and isinstance(preference.rules, dict) else {}
    entry = rules.get("bark_content")
    # 已存在但失效的记录不能使第一次打开菜单时的旧确认按钮重新有效。
    seed = preference.revision.hex if entry is not None else ""
    fallback = ContentState("private", "", _revision(binding, seed), binding.version.hex, None)
    if not isinstance(entry, dict) or entry.get("binding") != binding.version.hex:
        return fallback
    try:
        # 旧版关闭再重开监听时设备编号不变，新的监听周期仍需本人重新选择内容。
        if entry["private_since"] != _utc(binding.private_since):
            return fallback
        mode, pending = entry["mode"], entry["pending"]
        revision, delivery_revision = entry["revision"], entry["delivery_revision"]
        since = datetime.fromisoformat(entry["since"]) if entry["since"] is not None else None
    except (KeyError, TypeError, ValueError):
        return fallback
    if (
        mode not in CONTENT_MODES or pending not in ("", "summary", "full")
        or (pending and CONTENT_MODES.index(pending) <= CONTENT_MODES.index(mode))
        or (mode != "private" and since is None) or (since is not None and timezone.is_naive(since))
        or not all(
            isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value) for value in (revision, delivery_revision)
        )
    ):
        return fallback
    return ContentState(mode, pending, _revision(binding, revision), delivery_revision, since)


def _clear_previews(notices: QuerySet[BarkPersonalNotice]) -> None:
    # 留下去重记录。设备测试和仅含时间的旧任务仍走原来的投递前复核流程。
    notices.filter(message_id__isnull=False, private_preview__isnull=False).update(
        private_preview=None, next_attempt_at=None, lease_id=None,
    )


def clear_previews(binding: BarkBinding) -> None:
    _clear_previews(BarkPersonalNotice.objects.filter(binding=binding))


def clear_previews_for_owner(bot_id: int, telegram_bot_id: int, owner_id: int) -> None:
    devices = BarkBinding.objects.filter(
        bot_id=bot_id, telegram_bot_id=telegram_bot_id, user__telegram_id=owner_id,
    )
    _clear_previews(BarkPersonalNotice.objects.filter(binding__in=devices))


def activate_preselection(binding: BarkBinding, started_at: datetime) -> None:
    """仅由新版本的本人开启操作调用，在同一事务中承接本次开启前的选择。"""
    if binding.private_since is not None or binding.private_account_id is not None:
        return
    preference = NoticePreference.objects.select_for_update().filter(**content_owner(binding)).first()
    if not preference:
        return
    previous = content_state(binding, preference)
    if previous.mode == "private" and not previous.pending:
        return
    # 已确认的内容从本次开启起生效。后台的申请仍保持待确认。
    preference.revision = uuid4()
    preference.rules["bark_content"].update(
        private_since=_utc(started_at), revision=preference.revision.hex,
        delivery_revision=uuid4().hex, since=_utc(started_at) if previous.mode != "private" else None,
    )
    preference.save(update_fields=["rules", "revision"])


def apply_content_change(
    binding: BarkBinding, preference: NoticePreference, mode: str, *, confirmed: bool, reset: bool = False,
) -> ContentState:
    """调用方依次锁定设备和偏好。仅在实际授权范围变化时作废排队的旧预览。"""
    if mode not in CONTENT_MODES:
        raise ValueError("请选择隐私、摘要或正文。")
    current = content_state(binding, preference)
    pending = ""
    if not confirmed and CONTENT_MODES.index(mode) > CONTENT_MODES.index(current.mode):
        pending, mode = mode, current.mode
    # 后台重复提交保持幂等。本人再次选择当前范围时仍作废其余旧确认按钮。
    if not confirmed and (mode, pending) == (current.mode, current.pending):
        return current
    since, delivery_revision = current.since, current.delivery_revision
    if reset or current.mode != mode:
        clear_previews(binding)
        since, delivery_revision = timezone.now(), uuid4().hex
    preference.revision = uuid4()
    preference.rules["bark_content"] = {
        "binding": binding.version.hex, "mode": mode, "pending": pending,
        "revision": preference.revision.hex, "delivery_revision": delivery_revision,
        "since": _utc(since), "private_since": _utc(binding.private_since),
    }
    preference.save(update_fields=["rules", "revision"])
    return content_state(binding, preference)
