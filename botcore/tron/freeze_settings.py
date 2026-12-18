"""冻结提示源、公开地址群播的配置和并发写入。"""

import json
from dataclasses import dataclass
from uuid import UUID, uuid4

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from botcore.bot.transport import telegram_bot_id_from_token
from botcore.models import (
    TelegramBotGroup, TelegramGroup, TelegramLoginAccount, TronAddress, TronFreezeBroadcast, TronFreezeSettings,
)
from botcore.tron.freeze_config import sentinel_accounts
from botcore.tron.persistence import reserve_sqlite_write


_GROUPS = (TelegramGroup.GroupType.GROUP, TelegramGroup.GroupType.SUPERGROUP)
_EMPTY_VERSION = UUID(int=0)


class FreezeSettingsConflict(Exception):
    """配置或所选对象已变更，需重新确认。"""


@dataclass
class FreezeSettingsSnapshot:
    settings: TronFreezeSettings
    accounts: dict[int, TelegramLoginAccount]
    groups: dict[int, TelegramBotGroup]
    broadcasts: list[TronFreezeBroadcast]

    @property
    def version(self) -> str:
        # 登录账号、机器人和群组都可能沿用本地编号但更换 Telegram 身份。
        state = [
            self.settings.version.hex, self.settings.sentinel_account_id,
            [(pk, row.telegram_id) for pk, row in self.accounts.items()],
            [(pk, row.bot_id, row.bot.telegram_id, row.group.telegram_id) for pk, row in self.groups.items()],
            [row.pk for row in self.broadcasts],
        ]
        return salted_hmac("botcore.tron.freeze", json.dumps(state), algorithm="sha256").hexdigest()


def _accounts():
    return sentinel_accounts().order_by("pk")


def _groups():
    return TelegramBotGroup.objects.select_related("bot", "group").filter(
        group__is_active=True, group__telegram_id__lt=0, group_type__in=_GROUPS,
        group__group_type__in=_GROUPS, bot__enabled=True, bot__telegram_id__gt=0,
    ).order_by("pk")


def read_settings() -> FreezeSettingsSnapshot:
    current = TronFreezeSettings.objects.filter(pk=1).first() or TronFreezeSettings(version=_EMPTY_VERSION)
    accounts = _accounts().only("id", "username", "telegram_id")
    groups = _groups().only("id", "title", "bot__name", "bot__telegram_id", "group__title", "group__telegram_id")
    broadcasts = TronFreezeBroadcast.objects.select_related("bot_group__bot", "bot_group__group").only(
        "id", "address_id", "address_value", "chat_id", "bot_group__title",
        "bot_group__bot__name", "bot_group__group__title",
    ).order_by("pk")
    # 原账号已换号时，先关闭旧绑定，再由管理员重新选择新身份。
    available = {
        row.pk: row for row in accounts
        if row.pk != current.sentinel_account_id or row.telegram_id == current.sentinel_telegram_id
    }
    return FreezeSettingsSnapshot(
        current, available, {g.pk: g for g in groups}, list(broadcasts),
    )


def _lock_settings() -> TronFreezeSettings:
    query = TronFreezeSettings.objects.filter(pk=1)
    reserve_sqlite_write(query, "version")
    current, _ = query.select_for_update().get_or_create(pk=1, defaults={"version": _EMPTY_VERSION})
    return current


def _require_version(version: str) -> None:
    if not constant_time_compare(read_settings().version, version):
        raise FreezeSettingsConflict("冻结预警设置或可选身份已变更，请刷新后再保存。")


def _changed(current: TronFreezeSettings) -> None:
    current.version = uuid4()
    current.save()


@transaction.atomic
def update_sources(*, version: str, pending_enabled: bool, sentinel_account: int | None) -> FreezeSettingsSnapshot:
    current = _lock_settings()
    account = None
    if sentinel_account is not None:
        account = _accounts().select_for_update().filter(pk=sentinel_account).first()
        if account is None:
            raise FreezeSettingsConflict("请选择已登录且未用于 Bark 私聊监听的账号。")
        if current.sentinel_account_id == sentinel_account and current.sentinel_telegram_id != account.telegram_id:
            raise FreezeSettingsConflict("原监听账号已更换身份，请先关闭原绑定，再重新选择。")
    _require_version(version)
    identity = account.telegram_id if account else None
    pending_changed = current.pending_enabled != pending_enabled
    account_changed = (current.sentinel_account_id, current.sentinel_telegram_id) != (sentinel_account, identity)
    if pending_changed or account_changed:
        now = timezone.now()
        if pending_changed:
            current.pending_enabled = pending_enabled
            current.pending_since = now if pending_enabled else None
        if account_changed:
            current.sentinel_account = account
            current.sentinel_telegram_id = identity
            current.sentinel_since = now if account else None
        _changed(current)
    return read_settings()


@transaction.atomic
def create_broadcast(
    *, version: str, address_id: int, address: str, group_id: int, chat_id: str,
) -> FreezeSettingsSnapshot:
    current = _lock_settings()
    target = _groups().select_for_update().filter(pk=group_id).first()
    if target is None or str(target.group.telegram_id) != chat_id:
        raise FreezeSettingsConflict("机器人或群组已变更或停用，请重新选择。")
    token = target.bot.resolve_token()
    if (
        not target.bot.enabled
        or not token
        or telegram_bot_id_from_token(token) != target.bot.telegram_id
    ):
        raise FreezeSettingsConflict("机器人身份不一致，请先同步机器人身份。")
    monitored = TronAddress.objects.select_for_update().filter(pk=address_id, enabled=True).first()
    if monitored is None or monitored.address != address:
        raise FreezeSettingsConflict("监听地址已变更或停用，请重新选择。")
    _require_version(version)
    identity = {
        "telegram_bot_id": target.bot.telegram_id, "chat_id": target.group.telegram_id, "address_value": address,
    }
    binding, created = TronFreezeBroadcast.objects.get_or_create(
        address=monitored, bot_group=target, defaults=identity,
    )
    if created:
        _changed(current)
    elif any(getattr(binding, name) != value for name, value in identity.items()):
        raise FreezeSettingsConflict("旧绑定身份已失效，请删除旧绑定后重新添加。")
    return read_settings()


@transaction.atomic
def delete_broadcast(pk: int) -> FreezeSettingsSnapshot:
    current = _lock_settings()
    # 重试只针对原绑定编号，不能删除同地址重新创建的新绑定。
    count, _ = TronFreezeBroadcast.objects.filter(pk=pk).delete()
    if count:
        _changed(current)
    return read_settings()
