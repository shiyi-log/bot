"""把旧版 TRON 记录复制到空的 Redis 持久命名空间。"""

from collections import defaultdict
from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from botcore.models import TronAddress, TronAlert, TronBlockCursor, TronNotification, TronTransferEvent
from botcore.tron.redis_store import TronRedisStore, TronRedisTransaction, TronRedisUnavailable
from botcore.tron.scan_cursor import CURSOR_ESTABLISHED, is_scan_cursor_established, verify_established_scan_cursor
from botcore.tron.transaction_indexes import alert_index_keys, event_index_keys, normalized_tx_id


_COLLECTIONS = (
    "cursor", "events", "event_index", "events_by_tx", "alerts", "alert_index", "notifications",
    "notification_index", "notification_bot_retry", "permissions", "resource_baselines", "transfer_daily",
    "freeze_proposals", "freeze_checks", "freeze_check_index",
    "freeze_group_notices", "freeze_group_index", "freeze_signal_index", "freeze_source_cursor", "freeze_activity",
)


def _json_record(record: dict) -> dict:
    return {
        key: value.isoformat() if isinstance(value, datetime) else str(value) if isinstance(value, UUID) else value
        for key, value in record.items()
    }


def _read_legacy_records() -> dict[str, list[dict]]:
    """从已停写的 SQL 库读取历史编号、去重键和现有发送租约。"""
    with transaction.atomic():
        return {
            "cursor": list(TronBlockCursor.objects.values("network", "next_block", "last_scanned_block", "updated_at")),
            "events": list(TronTransferEvent.objects.values()),
            "alerts": list(TronAlert.objects.values(
                "id", "address_id", "address__address", "address__label", "alert_type", "block_number",
                "block_timestamp", "tx_id", "event_index", "previous_value", "current_value", "created_at",
            )),
            "notifications": list(TronNotification.objects.values()),
            "permissions": list(
                TronAddress.objects.exclude(permission_snapshot={}).values(
                    "id", "address", "monitoring_generation", "permission_snapshot",
                ),
            ),
        }


def import_legacy_tron_records(store: TronRedisStore) -> dict[str, int] | None:
    """在一次 Redis 提交中导入历史并标记就绪。重复执行时复用现有状态。"""
    if store.get("meta", "initialized"):
        def verify(txn: TronRedisTransaction) -> None:
            initialized = txn.get("meta", "initialized")
            if not initialized:
                raise TronRedisUnavailable("TRON Redis 持久存储尚未初始化。")
            verify_established_scan_cursor(txn, initialized)

        store.atomic(verify)
        return None

    records = _read_legacy_records()
    counts = {name: len(rows) for name, rows in records.items()}

    def write(txn: TronRedisTransaction) -> dict[str, int] | None:
        initialized = txn.get("meta", "initialized")
        if initialized:
            verify_established_scan_cursor(txn, initialized)
            return None
        if any(store.records(collection) for collection in _COLLECTIONS):
            raise TronRedisUnavailable("TRON Redis 已有数据但缺少初始化标记，请先检查备份和命名空间。")

        for cursor in records["cursor"]:
            txn.put("cursor", cursor["network"], _json_record(cursor))
        event_ids_by_tx = defaultdict(list)
        for event in records["events"]:
            identifier = event["id"]
            txn.put("events", identifier, _json_record(event))
            key = event_index_keys(event["tx_id"], event["event_index"])[0]
            txn.put("event_index", key, {"id": identifier})
            # 保留全部历史编号，审核时不能将同一合约的冲突记录视为唯一凭证。
            if tx_id := normalized_tx_id(event["tx_id"]):
                event_ids_by_tx[tx_id].append(identifier)
            txn.reserve_id("events", identifier)
        for tx_id, identifiers in event_ids_by_tx.items():
            txn.put("events_by_tx", tx_id, {"event_ids": identifiers})
        for item in records["alerts"]:
            alert = item.copy()
            identifier = alert["id"]
            address_id = alert.pop("address_id")
            alert["address"] = address_id
            alert["address_value"] = alert.pop("address__address")
            alert["address_label"] = alert.pop("address__label")
            txn.put("alerts", identifier, _json_record(alert))
            if alert["tx_id"]:
                key = alert_index_keys(address_id, alert)[0]
                txn.put("alert_index", key, {"id": identifier})
            txn.reserve_id("alerts", identifier)
        for notice in records["notifications"]:
            identifier = notice["id"]
            txn.put("notifications", identifier, _json_record(notice))
            key = f'{notice["subscription_id"]}:{notice["kind"]}:{notice["source_id"]}'
            txn.put("notification_index", key, {"id": identifier})
            txn.reserve_id("notifications", identifier)
        for address in records["permissions"]:
            txn.put("permissions", address["id"], {
                "address_value": address["address"],
                "generation": address["monitoring_generation"],
                "snapshot": address["permission_snapshot"],
            })
        txn.put("meta", "initialized", {
            "version": 1, "imported_at": timezone.now().isoformat(),
            CURSOR_ESTABLISHED: any(
                cursor["network"] == "mainnet" and is_scan_cursor_established(cursor) for cursor in records["cursor"]
            ),
        })
        return counts

    return store.atomic(write)
