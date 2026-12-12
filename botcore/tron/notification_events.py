"""根据链上事件生成当前订阅的 Redis 待发送提醒。"""

from collections.abc import Iterable, Mapping
from datetime import datetime
from decimal import Decimal

from django.db import connection
from django.utils import timezone

from botcore.models import TronAlert, TronNotification, TronSubscription, TronTransferEvent
from botcore.tron.redis_store import TronRedisTransaction, TronRedisUnavailable


def _notice(
    subscription_id: int, kind: str, source_id: int, observed_at: datetime, text: str,
) -> dict:
    return {
        "subscription_id": subscription_id,
        "kind": kind,
        "source_id": source_id,
        "observed_at": observed_at.isoformat(),
        "text": text,
        "status": TronNotification.Status.PENDING,
        "attempts": 0,
        "next_attempt_at": timezone.now().isoformat(),
        "lease_id": None,
        "lease_until": None,
        "finished_at": None,
    }


def load_transfer_subscriptions(address_ids: list[int]) -> dict[str, list[TronSubscription]]:
    """在 Redis 事务前分批按地址主键读取当前转账订阅。

    结果以链上地址字符串分组，只包括已启用地址且设置转账开始时间的订阅。
    空输入或无匹配时返回空字典。SQL 查询失败会向上传播，阻止本区块提交。
    """
    subscriptions_by_address: dict[str, list[TronSubscription]] = {}
    batch_size = connection.features.max_query_params or 1000
    for offset in range(0, len(address_ids), batch_size):
        subscriptions = TronSubscription.objects.filter(
            address_id__in=address_ids[offset:offset + batch_size],
            address__enabled=True,
            transfer_started_at__isnull=False,
        ).select_related("address").only(
            "address__address", "transfer_started_at", "incoming_only", "trx_threshold_sun", "usdt_threshold_sun",
        )
        for subscription in subscriptions:
            subscriptions_by_address.setdefault(subscription.address.address, []).append(subscription)
    return subscriptions_by_address


def transfer_direction(address: str, sender: str, recipient: str) -> str:
    if sender == recipient:
        return "自转账"
    return "收入" if address == recipient else "支出"


def valid_daily_totals(totals: object) -> bool:
    return isinstance(totals, dict) and all(
        type(totals.get(field)) is int and totals[field] >= 0 for field in ("income_sun", "expense_sun")
    )


def _record_daily_totals(
    transaction: TronRedisTransaction, subscription: TronSubscription, event: TronTransferEvent, direction: str,
) -> dict[str, int]:
    """同一订阅每个币种只保留最近一个监测日，转账去重后与游标一并提交。"""
    key = f"{subscription.pk}:{event.currency}"
    period = {
        "day": timezone.localdate(event.block_timestamp).isoformat(),
        "started_at": subscription.transfer_started_at.isoformat(),
        "contract": event.contract_address,
    }
    previous = transaction.get("transfer_daily", key)
    if previous is not None and (
        not isinstance(previous.get("period"), dict) or not valid_daily_totals(previous.get("totals"))
    ):
        raise TronRedisUnavailable("TRON 转账日统计记录格式无效。")
    if previous and previous["period"] == period:
        totals = previous["totals"]
    else:
        totals = {"income_sun": 0, "expense_sun": 0}
    if direction != "自转账":
        field = "income_sun" if direction == "收入" else "expense_sun"
        totals[field] += event.amount_sun
        transaction.put("transfer_daily", key, {"period": period, "totals": totals})
    return totals


def build_transfer_notifications(
    transaction: TronRedisTransaction, event: TronTransferEvent,
    subscriptions_by_address: Mapping[str, Iterable[TronSubscription]],
) -> list[dict]:
    """仅对新入库的转账累计收支，再按订阅方向和阈值生成提醒。"""
    if event.block_timestamp is None:
        return []

    threshold_field = "usdt_threshold_sun" if event.currency == "USDT" else "trx_threshold_sun"
    subscriptions = list(subscriptions_by_address.get(event.to_address, ()))
    if event.from_address != event.to_address:
        subscriptions.extend(subscriptions_by_address.get(event.from_address, ()))
    amount = Decimal(event.amount_sun).scaleb(-6).normalize()
    formatted_time = timezone.localtime(event.block_timestamp).strftime("%Y-%m-%d %H:%M:%S %z")
    notifications = []
    for subscription in subscriptions:
        if subscription.transfer_started_at is None or subscription.transfer_started_at >= event.block_timestamp:
            continue
        address = subscription.address.address
        direction = transfer_direction(address, event.from_address, event.to_address)
        totals = _record_daily_totals(transaction, subscription, event, direction)
        if (
            (subscription.incoming_only and direction == "支出")
            or getattr(subscription, threshold_field) > event.amount_sun
        ):
            continue
        # 保留旧版投递进程可直接发送的纯文本。私有备注和余额只在投递时读取。
        notice = _notice(
            subscription.pk, TronNotification.Kind.TRANSFER, event.pk, event.block_timestamp, (
                f"TRON 转账提醒\n{direction} {amount:f} {event.currency}\n"
                f"监听地址：{address}\n付款地址：{event.from_address}\n收款地址：{event.to_address}\n"
                f"区块时间：{formatted_time}\n交易哈希：{event.tx_id}"
            ),
        )
        notifications.append({**notice, "daily_totals": totals})
    return notifications


def build_resource_notifications(
    alert: TronAlert, subscriptions: Iterable[TronSubscription], *,
    previous_sampled_at: datetime | None, sampled_at: datetime,
) -> list[dict]:
    """仅推送两次有效采样之间达到订阅阈值的可用资源变化。"""
    if previous_sampled_at is None:
        return []

    changes = []
    for field, label, threshold_field in (
        ("energy_available", "可用能量", "energy_threshold"),
        ("bandwidth_available", "可用带宽", "bandwidth_threshold"),
    ):
        previous = alert.previous_value.get(field)
        current = alert.current_value.get(field)
        if type(previous) is int and type(current) is int and previous != current:
            changes.append((label, threshold_field, previous, current, current - previous))
    if not changes:
        return []

    address = alert.address.address
    formatted_time = timezone.localtime(sampled_at).strftime("%Y-%m-%d %H:%M:%S %z")
    notifications = []
    for subscription in subscriptions:
        if subscription.resource_started_at is None or subscription.resource_started_at > previous_sampled_at:
            continue
        lines = [
            f"{label}：{previous} → {current}（{delta:+d}）"
            for label, threshold_field, previous, current, delta in changes
            if abs(delta) >= getattr(subscription, threshold_field)
        ]
        if lines:
            text = "\n".join([
                "TRON 资源变动提醒", f"监听地址：{address}", *lines, f"检查时间：{formatted_time}",
            ])
            notifications.append(_notice(
                subscription.pk, TronNotification.Kind.RESOURCE, alert.pk, sampled_at, text,
            ))
    return notifications


def queue_notifications(transaction, notices: list[dict]) -> int:
    """在调用方持有的 Redis 事务内去重并加入待发队列。"""
    count = 0
    for notice in notices:
        # 沿用持久索引的编码：数字订阅和来源编号夹着固定的 transfer 或 resource 类型。
        key = f"{notice['subscription_id']}:{notice['kind']}:{notice['source_id']}"
        if transaction.get("notification_index", key) is not None:
            continue
        identifier = transaction.next_id("notifications")
        transaction.put("notifications", identifier, {**notice, "id": identifier})
        transaction.put("notification_index", key, {"id": identifier})
        count += 1
    return count
