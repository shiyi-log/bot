"""管理监控地址配置与订阅的采集范围。"""

from typing import Any

from django.db import transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from botcore.models import TronAddress, TronSubscription
from botcore.tron.persistence import reserve_sqlite_write


def eligible_addresses(queryset: QuerySet[TronAddress] | None = None) -> QuerySet[TronAddress]:
    """返回可继续筛选的地址查询集。省略 queryset 时从全部地址筛选。

    地址须启用，且由后台管理或有至少一条已设置转账或资源开始时间的订阅。
    使用 Exists 检查订阅，避免因多条订阅增加同一地址的结果行。
    """
    if queryset is None:
        queryset = TronAddress.objects.all()
    subscriptions = TronSubscription.objects.filter(address_id=OuterRef("pk")).filter(
        Q(transfer_started_at__isnull=False) | Q(resource_started_at__isnull=False),
    )
    return queryset.filter(enabled=True).filter(Q(admin_managed=True) | Exists(subscriptions))


@transaction.atomic
def update_managed_address(instance: TronAddress, values: dict[str, Any]) -> TronAddress:
    """在后台修改地址时，按地址锁协调地址监控与订阅变更。"""
    selected = TronAddress.objects.filter(pk=instance.pk)
    reserve_sqlite_write(selected, "enabled")
    current = selected.select_for_update().get()
    subscriptions = current.subscriptions.all()
    if "address" in values and values["address"] != current.address:
        subscriptions.delete()
        current.freeze_broadcasts.all().delete()
        current.monitoring_generation += 1
        current.balance_sun = 0
        current.usdt_balance_sun = 0
        current.last_transaction_id = ""
        current.status = TronAddress.Status.PENDING
        current.last_error = ""
        current.last_checked_at = None
        current.resource_snapshot = {}
        current.resource_sampled_at = None
        current.permission_snapshot = {}
    elif values.get("enabled") and not current.enabled:
        # 投递进程会复核地址状态和订阅生效时间，恢复监听前的通知将作废。
        resumed_at = timezone.now()
        current.freeze_broadcasts.all().update(created_at=resumed_at)
        subscriptions.filter(transfer_started_at__isnull=False).update(transfer_started_at=resumed_at)
        subscriptions.filter(resource_started_at__isnull=False).update(resource_started_at=resumed_at)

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
