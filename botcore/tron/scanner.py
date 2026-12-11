"""扫描已确认的 TRON 区块，保存观察事件与游标。"""

from collections.abc import Callable
from datetime import datetime
from typing import Any

from django.db import transaction
from django.utils import timezone

from botcore.commerce.chain_receipts import match_shop_receipts
from botcore.models import TronAddress, TronAlert, TronBlockCursor, TronTransferEvent
from botcore.tron.block_transfers import (
    APPROVE_METHOD_ID,
    iter_successful_contracts,
    parse_hex_address,
    parse_transfer_contract,
    parse_trc20_call,
)
from botcore.tron.normalization import normalize_permission_state
from botcore.tron.notification_events import enqueue_transfer_notifications
from botcore.tron.persistence import reserve_sqlite_write, scanner_process_lock
from botcore.tron.providers import DEFAULT_USDT_CONTRACT, TronBlockProvider
from botcore.tron.subscriptions import eligible_addresses


_BEFORE_GENESIS = -1


def _block_timestamp(block: dict[str, Any]) -> datetime | None:
    timestamp = ((block.get("block_header") or {}).get("raw_data") or {}).get("timestamp")
    return datetime.fromtimestamp(int(timestamp) / 1000, tz=timezone.get_current_timezone()) if timestamp else None


def parse_block_transfers(
    block: dict[str, Any], block_number: int, usdt_contract: str = DEFAULT_USDT_CONTRACT,
) -> list[dict[str, Any]]:
    block_time = _block_timestamp(block)
    events = []
    for tx_id, event_index, contract_type, value in iter_successful_contracts(block):
        transfer = parse_transfer_contract(contract_type, value, usdt_contract)
        if transfer is not None:
            events.append({
                "block_number": block_number,
                "block_timestamp": block_time,
                "tx_id": tx_id,
                "event_index": event_index,
                **transfer,
            })
    return events


def parse_block_alerts(block: dict[str, Any], block_number: int) -> list[dict[str, Any]]:
    block_time = _block_timestamp(block)
    alerts: list[dict[str, Any]] = []
    for tx_id, event_index, contract_type, value in iter_successful_contracts(block):
        if contract_type not in {"TriggerSmartContract", "AccountPermissionUpdateContract"}:
            continue
        owner_address = parse_hex_address(value.get("owner_address"))
        if not owner_address:
            continue
        if contract_type == "TriggerSmartContract":
            contract_address = parse_hex_address(value.get("contract_address"))
            call = parse_trc20_call(value.get("data"), APPROVE_METHOD_ID)
            if call is None or not contract_address:
                continue
            spender_address, amount = call
            alert_type = TronAlert.Type.AUTHORIZATION_CHANGED
            state = {
                "contract_address": contract_address,
                "owner_address": owner_address,
                "spender_address": spender_address,
                "amount_raw": str(amount),
            }
        else:
            alert_type = TronAlert.Type.PERMISSION_CHANGED
            state = _permission_update_state(value)
            if state is None:
                continue
        alerts.append({
            "alert_type": alert_type,
            "address_value": owner_address,
            "block_number": block_number,
            "block_timestamp": block_time,
            "tx_id": tx_id,
            "event_index": event_index,
            "current_value": state,
        })
    return alerts


def _permission_update_state(value: dict[str, Any]) -> dict[str, Any] | None:
    actives = value.get("actives")
    if actives is not None and not isinstance(actives, list):
        return None
    for permission in [value.get("owner"), value.get("witness"), *(actives or [])]:
        if permission is None:
            continue
        if not isinstance(permission, dict):
            return None
        keys = permission.get("keys")
        if keys is not None and (not isinstance(keys, list) or any(not isinstance(key, dict) for key in keys)):
            return None
    try:
        return normalize_permission_state(value)
    except OverflowError:
        return None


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
    shop_receipts = match_shop_receipts(events)
    matched = 0
    notifications = 0
    for event in events:
        monitored_transfer = event["from_address"] in monitored or event["to_address"] in monitored
        if not monitored_transfer and (event["tx_id"], event["event_index"]) not in shop_receipts:
            continue
        stored, created = TronTransferEvent.objects.get_or_create(
            tx_id=event["tx_id"],
            event_index=event["event_index"],
            defaults=event,
        )
        if created and monitored_transfer:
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
