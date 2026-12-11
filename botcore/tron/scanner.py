"""将确认的 TRON 区块结果和游标原子写入 Redis。"""

from collections.abc import Callable
from datetime import datetime
from typing import Any

from django.utils import timezone

from botcore.models import TronAddress, TronAlert, TronTransferEvent
from botcore.tron.addresses import hex_to_address
from botcore.tron.normalization import normalize_permission_state
from botcore.tron.notification_events import build_transfer_notifications, queue_notifications
from botcore.tron.providers import DEFAULT_USDT_CONTRACT, TronBlockProvider
from botcore.tron.redis_store import TronRedisStore, TronRedisTransaction, TronRedisUnavailable, get_tron_store
from botcore.tron.subscriptions import eligible_addresses


_BEFORE_GENESIS = -1


def _transaction_succeeded(tx: dict[str, Any]) -> bool:
    results = tx.get("ret") or []
    return bool(results) and all(str(item.get("contractRet", "")).upper() == "SUCCESS" for item in results)


def parse_block_transfers(block: dict[str, Any], block_number: int, usdt_contract: str = DEFAULT_USDT_CONTRACT) -> list[dict[str, Any]]:
    timestamp = ((block.get("block_header") or {}).get("raw_data") or {}).get("timestamp")
    block_time = datetime.fromtimestamp(int(timestamp) / 1000, tz=timezone.get_current_timezone()) if timestamp else None
    events = []
    for tx in block.get("transactions") or []:
        if not _transaction_succeeded(tx):
            continue
        tx_id = str(tx.get("txID", ""))
        for index, contract in enumerate(((tx.get("raw_data") or {}).get("contract") or [])):
            value = contract.get("parameter", {}).get("value", {})
            if contract.get("type") == "TransferContract":
                from_address = hex_to_address(str(value.get("owner_address", "")))
                to_address = hex_to_address(str(value.get("to_address", "")))
                if from_address and to_address:
                    events.append({"block_number": block_number, "block_timestamp": block_time, "tx_id": tx_id, "event_index": index, "currency": "TRX", "contract_address": "", "from_address": from_address, "to_address": to_address, "amount_sun": int(value.get("amount", 0) or 0)})
            elif contract.get("type") == "TriggerSmartContract":
                data = str(value.get("data", ""))
                contract_address = hex_to_address(str(value.get("contract_address", "")))
                if data.lower().startswith("a9059cbb") and len(data) >= 136 and contract_address.lower() == usdt_contract.lower():
                    to_address = hex_to_address(data[32:72])
                    amount = int(data[72:136], 16)
                    from_address = hex_to_address(str(value.get("owner_address", "")))
                    if from_address and to_address:
                        events.append({"block_number": block_number, "block_timestamp": block_time, "tx_id": tx_id, "event_index": index, "currency": "USDT", "contract_address": contract_address, "from_address": from_address, "to_address": to_address, "amount_sun": amount})
    return events


def parse_block_alerts(block: dict[str, Any], block_number: int) -> list[dict[str, Any]]:
    timestamp = ((block.get("block_header") or {}).get("raw_data") or {}).get("timestamp")
    block_time = datetime.fromtimestamp(int(timestamp) / 1000, tz=timezone.get_current_timezone()) if timestamp else None
    alerts: list[dict[str, Any]] = []
    for tx in block.get("transactions") or []:
        if not _transaction_succeeded(tx):
            continue
        tx_id = str(tx.get("txID", ""))
        for index, contract in enumerate(((tx.get("raw_data") or {}).get("contract") or [])):
            value = contract.get("parameter", {}).get("value", {})
            contract_type = contract.get("type")
            if contract_type == "TriggerSmartContract":
                data = str(value.get("data", ""))
                if not data.lower().startswith("095ea7b3") or len(data) < 136:
                    continue
                owner_address = hex_to_address(str(value.get("owner_address", "")))
                spender_address = hex_to_address(data[32:72])
                contract_address = hex_to_address(str(value.get("contract_address", "")))
                if not owner_address or not spender_address or not contract_address:
                    continue
                alerts.append(
                    {
                        "alert_type": TronAlert.Type.AUTHORIZATION_CHANGED,
                        "address_value": owner_address,
                        "block_number": block_number,
                        "block_timestamp": block_time,
                        "tx_id": tx_id,
                        "event_index": index,
                        "current_value": {
                            "contract_address": contract_address,
                            "owner_address": owner_address,
                            "spender_address": spender_address,
                            "amount_raw": str(int(data[72:136], 16)),
                        },
                    }
                )
            elif contract_type == "AccountPermissionUpdateContract":
                owner_address = hex_to_address(str(value.get("owner_address", "")))
                if not owner_address:
                    continue
                alerts.append(
                    {
                        "alert_type": TronAlert.Type.PERMISSION_CHANGED,
                        "address_value": owner_address,
                        "block_number": block_number,
                        "block_timestamp": block_time,
                        "tx_id": tx_id,
                        "event_index": index,
                        "current_value": normalize_permission_state(value),
                    }
                )
    return alerts


def scan_blocks(
    provider: TronBlockProvider, *, confirmations: int = 20, batch_size: int | None = None,
    should_stop: Callable[[], bool] | None = None,
    store: TronRedisStore | None = None,
    on_block_committed: Callable[[int, int], None] | None = None,
) -> dict[str, int]:
    """顺序扫到本次读取的已确认高度，逐块提交 Redis 结果和游标。"""
    if store is None:
        store = get_tron_store()
    latest = provider.get_latest_block_number()
    target = latest - max(confirmations, 0)
    result = {"latest": latest, "scanned": 0, "events": 0, "matched": 0, "alerts": 0, "notifications": 0}
    if target < 0:
        return result

    cursor = _load_scan_cursor(store, target)
    limit = None if batch_size is None else max(batch_size, 1)
    while limit is None or result["scanned"] < limit:
        if should_stop is not None and should_stop():
            break
        number = cursor["next_block"]
        if number > target:
            break
        block = provider.get_block(number)
        events = parse_block_transfers(block, number, getattr(provider, "usdt_contract", DEFAULT_USDT_CONTRACT))
        alerts = parse_block_alerts(block, number)

        def commit(txn: TronRedisTransaction):
            current = txn.get("cursor", "mainnet")
            if current is None:
                raise TronRedisUnavailable("TRON Redis 扫块游标不存在，请先恢复存储。")
            if number != current["next_block"]:
                return current, None
            updated_at = timezone.now().isoformat()
            counts = _write_scanned_block(txn, events, alerts, updated_at)
            updated = {"next_block": number + 1, "last_scanned_block": number, "updated_at": updated_at}
            txn.put("cursor", "mainnet", updated)
            return updated, counts

        cursor, counts = store.atomic(commit)
        if counts is None:
            continue
        matched, created_alerts, notifications = counts
        result["scanned"] += 1
        result["events"] += len(events)
        result["matched"] += matched
        result["alerts"] += created_alerts
        result["notifications"] += notifications
        if on_block_committed is not None:
            on_block_committed(number, target)
    return result


def _cursor_initialized(cursor: dict[str, Any]) -> bool:
    return cursor["next_block"] > 0 or cursor["last_scanned_block"] == _BEFORE_GENESIS


def _load_scan_cursor(store: TronRedisStore, first_block: int) -> dict[str, Any]:
    """先保存起扫高度，确保首次读块失败重试时沿用同一位置。"""
    cursor = store.get("cursor", "mainnet")
    if cursor is not None and _cursor_initialized(cursor):
        return cursor

    def initialize(txn: TronRedisTransaction) -> dict[str, Any]:
        if not txn.get("meta", "initialized"):
            raise TronRedisUnavailable("TRON Redis 持久存储尚未初始化。")
        current = txn.get("cursor", "mainnet")
        if current is not None and _cursor_initialized(current):
            return current
        # next_block 的旧默认值为 0，用前一高度区分已选定的创世块与未初始化游标。
        initial = {
            "next_block": first_block,
            "last_scanned_block": _BEFORE_GENESIS if first_block == 0 else 0,
            "updated_at": timezone.now().isoformat(),
        }
        txn.put("cursor", "mainnet", initial)
        return initial

    return store.atomic(initialize)


def _write_scanned_block(
    txn: TronRedisTransaction, events: list[dict[str, Any]], alerts: list[dict[str, Any]], created_at: str,
) -> tuple[int, int, int]:
    relevant_addresses = {alert["address_value"] for alert in alerts}
    for event in events:
        relevant_addresses.update((event["from_address"], event["to_address"]))
    # 监控地址和订阅仍由 SQL 管理。扫块只读取配置，区块结果一起提交到 Redis。
    monitored = eligible_addresses(TronAddress.objects.all()).in_bulk(
        sorted(relevant_addresses), field_name="address",
    )
    matched = 0
    notifications = 0
    for event in events:
        if event["from_address"] not in monitored and event["to_address"] not in monitored:
            continue
        matched += 1
        event_key = f"{event['tx_id']}:{event['event_index']}"
        if txn.get("event_index", event_key) is not None:
            continue
        event_id = txn.next_id("events")
        txn.put("events", event_id, {
            **event, "id": event_id, "created_at": created_at,
            "block_timestamp": _serialize_timestamp(event["block_timestamp"]),
        })
        txn.put("event_index", event_key, {"id": event_id})
        notices = build_transfer_notifications(TronTransferEvent(id=event_id, **event))
        notifications += queue_notifications(txn, notices)

    created_alerts = 0
    for alert in alerts:
        address = monitored.get(alert["address_value"])
        if address is None:
            continue
        alert_key = f"{address.pk}:{alert['alert_type']}:{alert['tx_id']}:{alert['event_index']}"
        if txn.get("alert_index", alert_key) is not None:
            continue
        permission_changed = alert["alert_type"] == TronAlert.Type.PERMISSION_CHANGED
        previous = {}
        if permission_changed:
            saved = txn.get("permissions", address.pk)
            previous = address.permission_snapshot
            if (
                saved is not None
                and saved["address_value"] == address.address
                and saved.get("generation", 0) == address.monitoring_generation
            ):
                previous = saved["snapshot"]
            txn.put("permissions", address.pk, {
                "address_value": address.address,
                "generation": address.monitoring_generation,
                "snapshot": alert["current_value"],
            })
        alert_id = txn.next_id("alerts")
        txn.put("alerts", alert_id, {
            **alert, "id": alert_id, "created_at": created_at, "address": address.pk, "address_label": address.label,
            "block_timestamp": _serialize_timestamp(alert["block_timestamp"]), "previous_value": previous,
        })
        txn.put("alert_index", alert_key, {"id": alert_id})
        created_alerts += 1
    return matched, created_alerts, notifications


def _serialize_timestamp(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None
