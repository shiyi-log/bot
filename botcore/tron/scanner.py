"""Scan confirmed TRON blocks and persist observed events and cursor progress."""

from collections.abc import Callable
from datetime import datetime
from typing import Any

from django.db import transaction
from django.utils import timezone

from botcore.models import TronAddress, TronAlert, TronBlockCursor, TronTransferEvent
from botcore.tron.addresses import hex_to_address
from botcore.tron.normalization import normalize_permission_state
from botcore.tron.notification_events import enqueue_transfer_notifications
from botcore.tron.persistence import reserve_sqlite_write, scanner_process_lock
from botcore.tron.providers import DEFAULT_USDT_CONTRACT, TronBlockProvider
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
) -> dict[str, int]:
    """顺序扫到本次读取的已确认高度，并逐块提交结果和游标。"""
    latest = provider.get_latest_block_number()
    target = latest - max(confirmations, 0)
    result = {"latest": latest, "scanned": 0, "events": 0, "matched": 0, "alerts": 0, "notifications": 0}
    if target < 0:
        return result

    cursor = _load_scan_cursor(target)
    limit = None if batch_size is None else max(batch_size, 1)
    while limit is None or result["scanned"] < limit:
        if should_stop is not None and should_stop():
            break
        number = cursor.next_block
        if number > target:
            break
        block = provider.get_block(number)
        events = parse_block_transfers(block, number, getattr(provider, "usdt_contract", DEFAULT_USDT_CONTRACT))
        alerts = parse_block_alerts(block, number)

        with scanner_process_lock(), transaction.atomic():
            reserve_sqlite_write(TronBlockCursor.objects.filter(pk=cursor.pk), "next_block")
            cursor = TronBlockCursor.objects.select_for_update().get(pk=cursor.pk)
            if number != cursor.next_block:
                continue
            matched, created_alerts, notifications = _write_scanned_block(events, alerts)
            cursor.last_scanned_block = number
            cursor.next_block = number + 1
            cursor.save(update_fields=["last_scanned_block", "next_block", "updated_at"])
        result["scanned"] += 1
        result["events"] += len(events)
        result["matched"] += matched
        result["alerts"] += created_alerts
        result["notifications"] += notifications
    return result


def _load_scan_cursor(first_block: int) -> TronBlockCursor:
    """先保存起扫高度，确保首次读块失败重试时沿用同一位置。"""
    initial = {"next_block": first_block}
    if first_block == 0:
        # next_block 的默认值也是 0，用前一高度区分已选定的创世块与未初始化游标。
        initial["last_scanned_block"] = _BEFORE_GENESIS
    with scanner_process_lock():
        cursor, created = TronBlockCursor.objects.get_or_create(network="mainnet", defaults=initial)
        if not created and cursor.next_block <= 0 and cursor.last_scanned_block != _BEFORE_GENESIS:
            # 在更新条件里重新检查游标，保留其他进程已经记录的进度。
            TronBlockCursor.objects.filter(pk=cursor.pk, next_block__lte=0).exclude(
                last_scanned_block=_BEFORE_GENESIS,
            ).update(**initial, updated_at=timezone.now())
            cursor.refresh_from_db()
        return cursor


def _write_scanned_block(events: list[dict[str, Any]], alerts: list[dict[str, Any]]) -> tuple[int, int, int]:
    relevant_addresses = {alert["address_value"] for alert in alerts}
    for event in events:
        relevant_addresses.update((event["from_address"], event["to_address"]))
    monitored = eligible_addresses(TronAddress.objects.select_for_update().order_by("pk")).in_bulk(
        sorted(relevant_addresses), field_name="address",
    )
    matched = 0
    notifications = 0
    for event in events:
        if event["from_address"] not in monitored and event["to_address"] not in monitored:
            continue
        stored, created = TronTransferEvent.objects.get_or_create(
            tx_id=event["tx_id"],
            event_index=event["event_index"],
            defaults=event,
        )
        if created:
            notifications += enqueue_transfer_notifications(stored)
        matched += 1

    created_alerts = 0
    for parsed_alert in alerts:
        alert = dict(parsed_alert)
        address = monitored.get(alert.pop("address_value"))
        if address is None:
            continue
        permission_changed = alert["alert_type"] == TronAlert.Type.PERMISSION_CHANGED
        _, created = TronAlert.objects.get_or_create(
            address=address,
            alert_type=alert["alert_type"],
            tx_id=alert["tx_id"],
            event_index=alert["event_index"],
            defaults={**alert, "previous_value": address.permission_snapshot if permission_changed else {}},
        )
        if created:
            created_alerts += 1
            if permission_changed and address.permission_snapshot != alert["current_value"]:
                address.permission_snapshot = alert["current_value"]
                address.save(update_fields=["permission_snapshot", "updated_at"])
    return matched, created_alerts, notifications
