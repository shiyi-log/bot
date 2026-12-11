"""根据链上事件生成当前订阅的 Redis 待发送提醒。"""

from datetime import datetime
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone

from botcore.models import TronAlert, TronNotification, TronSubscription, TronTransferEvent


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


def build_transfer_notifications(event: TronTransferEvent) -> list[dict]:
    """构造将与转账事件一起提交的提醒。"""
    if event.block_timestamp is None:
        return []

    threshold_field = "usdt_threshold_sun" if event.currency == "USDT" else "trx_threshold_sun"
    subscriptions = TronSubscription.objects.filter(
        Q(address__address=event.to_address) | Q(address__address=event.from_address, incoming_only=False),
        address__enabled=True,
        transfer_started_at__lt=event.block_timestamp,
        **{f"{threshold_field}__lte": event.amount_sun},
    ).select_related("address")
    amount = Decimal(event.amount_sun).scaleb(-6).normalize()
    formatted_time = timezone.localtime(event.block_timestamp).strftime("%Y-%m-%d %H:%M:%S %z")
    notifications = []
    for subscription in subscriptions:
        address = subscription.address.address
        if event.from_address == event.to_address:
            direction = "自转账"
        else:
            direction = "收入" if address == event.to_address else "支出"
        notifications.append(_notice(
            subscription.pk, TronNotification.Kind.TRANSFER, event.pk, event.block_timestamp, (
                f"TRON 转账提醒\n{direction} {amount:f} {event.currency}\n"
                f"监听地址：{address}\n付款地址：{event.from_address}\n收款地址：{event.to_address}\n"
                f"区块时间：{formatted_time}\n交易哈希：{event.tx_id}"
            ),
        ))
    return notifications


def build_resource_notifications(
    alert: TronAlert, *, previous_sampled_at: datetime | None, sampled_at: datetime,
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

    subscriptions = TronSubscription.objects.filter(
        address=alert.address, resource_started_at__lte=previous_sampled_at,
    )
    address = alert.address.address
    formatted_time = timezone.localtime(sampled_at).strftime("%Y-%m-%d %H:%M:%S %z")
    notifications = []
    for subscription in subscriptions:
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
        key = f"{notice['subscription_id']}:{notice['kind']}:{notice['source_id']}"
        if transaction.get("notification_index", key) is not None:
            continue
        identifier = transaction.next_id("notifications")
        transaction.put("notifications", identifier, {**notice, "id": identifier})
        transaction.put("notification_index", key, {"id": identifier})
        count += 1
    return count
