"""只向后台明确绑定地址的群组发送冻结提醒。"""

from datetime import datetime
from typing import Any

from django.db.models import F
from django.utils import timezone

from botcore.bot import tron_notification_messages
from botcore.bot.tron_notification_delivery import BATCH_SIZE, TronNotificationDelivery, _Lease, _ReadyNotice
from botcore.models import TelegramGroup, TronFreezeBroadcast, TronNotification
from botcore.tron.notification_events import FREEZE_ALERT_TYPES
from botcore.tron.redis_store import TronRedisStore, TronRedisTransaction


_COLLECTION = "freeze_group_notices"
_INDEX = "freeze_group_index"
_GROUP_TYPES = (TelegramGroup.GroupType.GROUP, TelegramGroup.GroupType.SUPERGROUP)


def _bindings():
    # 机器人停用时沿用原有投递退避，群组迁移或机器人身份更换则不能沿用旧绑定。
    return TronFreezeBroadcast.objects.filter(
        address__enabled=True, address_value=F("address__address"),
        bot_group__group__is_active=True, bot_group__group__group_type__in=_GROUP_TYPES,
        bot_group__group_type__in=_GROUP_TYPES, chat_id__lt=0, chat_id=F("bot_group__group__telegram_id"),
        telegram_bot_id__gt=0, telegram_bot_id=F("bot_group__bot__telegram_id"),
    )


def load_freeze_groups(address_ids: set[int]) -> dict[int, list[TronFreezeBroadcast]]:
    """在进入 Redis 事务之前只读取绑定。无需读取群名、个人订阅或机器人令牌。"""
    groups: dict[int, list[TronFreezeBroadcast]] = {}
    for binding in _bindings().filter(address_id__in=address_ids):
        groups.setdefault(binding.address_id, []).append(binding)
    return groups


def _observed(alert: dict) -> datetime | None:
    state = alert.get("current_value")
    if not isinstance(state, dict) or alert.get("alert_type") not in FREEZE_ALERT_TYPES:
        return None
    try:
        instant = datetime.fromisoformat(alert.get("block_timestamp") or state.get("observed_at"))
    except (ValueError, TypeError):
        return None
    return instant if timezone.is_aware(instant) else None


def _matches(binding: TronFreezeBroadcast, alert: dict, observed: datetime) -> bool:
    return (
        binding.created_at < observed
        and binding.address_id == alert.get("address")
        and binding.address_value == alert.get("address_value") == alert["current_value"].get("target_address")
        and not alert.get("resolved_by_tx_id")
        and not alert.get("superseded_by")
    )


def queue_freeze_groups(
    txn: TronRedisTransaction, alerts: list[dict], groups: dict[int, list[TronFreezeBroadcast]],
) -> int:
    """与告警一起提交。完成后保留绑定和来源的去重索引，避免重放已发送的提醒。"""
    count = 0
    now = timezone.now().isoformat()
    for alert in alerts:
        observed = _observed(alert)
        if observed is None:
            continue
        for binding in groups.get(alert["address"], ()):
            if not _matches(binding, alert, observed):
                continue
            key = f"{binding.pk}:{alert['id']}"
            if txn.get(_INDEX, key) is not None:
                continue
            pk = txn.next_id(_COLLECTION)
            txn.put(_COLLECTION, pk, {
                "id": pk, "binding_id": binding.pk, "bot_group_id": binding.bot_group_id,
                "bound_at": binding.created_at.isoformat(), "source_id": alert["id"],
                "alert_type": alert["alert_type"], "observed_at": observed.isoformat(),
                "status": TronNotification.Status.PENDING, "attempts": 0, "next_attempt_at": now,
                "lease_id": None, "lease_until": None,
            })
            txn.put(_INDEX, key, {"id": pk})
            count += 1
    return count


class _GroupLease(_Lease):
    collection = _COLLECTION

    def save(self, txn: TronRedisTransaction, record: dict[str, Any], **fields: Any) -> None:
        if fields.get("status", record["status"]) != TronNotification.Status.PENDING:
            txn.delete(self.collection, self.notification_id)
        else:
            super().save(txn, record, **fields)


class FreezeGroupDelivery(TronNotificationDelivery):
    """与私聊共用身份验证、限流、重试和租约规则，群组消息单独领取。"""

    lease_type = _GroupLease

    @staticmethod
    def due_ids(store: TronRedisStore) -> list[int]:
        return store.due_freeze_group_notices(timezone.now(), BATCH_SIZE)

    @staticmethod
    def load_notice(txn: TronRedisTransaction, record: dict, with_recipient: bool) -> _ReadyNotice | None:
        if any(type(record.get(key)) is not int or record[key] <= 0 for key in ("id", "binding_id", "source_id")):
            return None
        key = f"{record['binding_id']}:{record['source_id']}"
        if txn.get(_INDEX, key) != {"id": record["id"]}:
            return None
        alert = txn.get("alerts", record["source_id"])
        if (
            not alert or alert.get("id") != record["source_id"]
            or alert.get("alert_type") != record.get("alert_type")
        ):
            return None
        observed = _observed(alert)
        if observed is None or observed.isoformat() != record.get("observed_at"):
            return None
        binding = _bindings().select_related("bot_group__bot").filter(pk=record["binding_id"]).first()
        if (
            binding is None or binding.bot_group_id != record.get("bot_group_id")
            or binding.created_at.isoformat() != record.get("bound_at") or not _matches(binding, alert, observed)
        ):
            return None
        return _ReadyNotice(
            record, binding.bot_group.bot, binding.telegram_bot_id, binding.chat_id,
            f"群广播绑定 #{binding.pk}" if with_recipient else None,
            lambda _: tron_notification_messages.freeze_message(alert),
        )
