"""共享地址的采集范围与订阅通知状态。"""

from django.db import transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from botcore.models import TronAddress, TronNotification, TronSubscription
from botcore.tron.persistence import reserve_sqlite_write


def eligible_addresses(queryset: QuerySet[TronAddress] | None = None) -> QuerySet[TronAddress]:
    """只采集后台启用且有人订阅或由后台管理的地址。"""
    if queryset is None:
        queryset = TronAddress.objects.all()
    subscriptions = TronSubscription.objects.filter(address_id=OuterRef("pk")).filter(
        Q(transfer_started_at__isnull=False) | Q(resource_started_at__isnull=False),
    )
    return queryset.filter(enabled=True).filter(Q(admin_managed=True) | Exists(subscriptions))


def cancel_notifications(subscriptions: QuerySet[TronSubscription], kind: str | None = None) -> int:
    """取消仍待发送的通知，让已认领但尚未发送的通知失去租约。"""
    pending = TronNotification.objects.filter(subscription__in=subscriptions, status=TronNotification.Status.PENDING)
    if kind is not None:
        pending = pending.filter(kind=kind)
    return pending.update(
        status=TronNotification.Status.CANCELLED, finished_at=timezone.now(), lease_id=None, lease_until=None,
    )


@transaction.atomic
def update_managed_address(instance: TronAddress, values: dict[str, str | bool]) -> TronAddress:
    """在后台修改地址时，按地址锁协调扫块与订阅停用。"""
    selected = TronAddress.objects.filter(pk=instance.pk)
    reserve_sqlite_write(selected, "enabled")
    current = selected.select_for_update().get()
    subscriptions = current.subscriptions.all()
    if "address" in values and values["address"] != current.address:
        subscriptions.delete()
        current.balance_sun = 0
        current.usdt_balance_sun = 0
        current.last_transaction_id = ""
        current.status = TronAddress.Status.PENDING
        current.last_error = ""
        current.last_checked_at = None
        current.resource_snapshot = {}
        current.resource_sampled_at = None
        current.permission_snapshot = {}
    elif "enabled" in values and values["enabled"] != current.enabled:
        if values["enabled"]:
            resumed_at = timezone.now()
            subscriptions.filter(transfer_started_at__isnull=False).update(transfer_started_at=resumed_at)
            subscriptions.filter(resource_started_at__isnull=False).update(resource_started_at=resumed_at)
        else:
            cancel_notifications(subscriptions)

    for field, value in values.items():
        setattr(current, field, value)
    current.save()
    return current


@transaction.atomic
def delete_managed_addresses(addresses: QuerySet[TronAddress]) -> None:
    """删除地址前先锁定采集和订阅写入所用的地址行。"""
    if transaction.get_connection().vendor == "sqlite":
        reserve_sqlite_write(addresses, "enabled")
    else:
        list(addresses.order_by("pk").select_for_update().values_list("pk", flat=True))
    addresses.delete()
