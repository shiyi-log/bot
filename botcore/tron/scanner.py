"""将 TRON 区块结果和游标原子写入 Redis。"""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime
from typing import Any

from django.utils import timezone

from botcore.commerce.chain_receipts import (
    SHOP_USDT_CONTRACTS,
    ShopReceiptMatches,
    match_shop_receipts,
    queue_recharge_check,
)
from botcore.models import TronAddress, TronAlert, TronSubscription, TronTransferEvent
from botcore.tron.addresses import is_valid_tron_address
from botcore.tron.approval_history import parse_approval, resolve_revocations
from botcore.tron.block_transfers import (
    iter_successful_contracts,
    parse_hex_address,
    parse_transfer_contract,
    parse_trc10_transfer,
)
from botcore.tron.freeze_events import prepare_freeze_delivery
from botcore.tron.freeze_monitor import check_freeze_calls, defer_checks, retry_freeze_checks, write_freeze_alerts
from botcore.tron.normalization import normalize_permission_state, snapshot_integer
from botcore.tron.notification_events import (
    build_chain_notifications,
    build_transfer_notifications,
    load_block_subscriptions,
    queue_notifications,
)
from botcore.tron.providers import DEFAULT_USDT_CONTRACT, TronBlockProvider
from botcore.tron.redis_store import TronRedisStore, TronRedisTransaction, TronRedisUnavailable, get_tron_store
from botcore.tron.scan_cursor import (
    CURSOR_LOST,
    is_scan_cursor_established,
    last_committed_height,
    load_scan_cursor,
    skip_recharge_backlog,
)
from botcore.tron.subscriptions import eligible_addresses
from botcore.tron.transaction_assets import AssetGroups, merge_asset_notices, prepare_asset_groups, transaction_notices
from botcore.tron.transaction_indexes import alert_index_keys, event_index_keys, normalized_tx_id


DEFAULT_CONFIRMATIONS = 0
MAX_FETCH_WORKERS = 4
MAX_SCAN_BACKLOG = 50


def _block_timestamp(block: dict[str, Any]) -> datetime | None:
    timestamp = ((block.get("block_header") or {}).get("raw_data") or {}).get("timestamp")
    return datetime.fromtimestamp(int(timestamp) / 1000, tz=timezone.get_current_timezone()) if timestamp else None


def parse_block_transfers(
    block: dict[str, Any], block_number: int, usdt_contract: str = DEFAULT_USDT_CONTRACT,
    *, extra_usdt_contracts: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """从区块的成功合约中解析 TRX 和指定合约的 USDT 转账。

    每项带调用方提供的 block_number、交易 ID、原合约下标和以最小单位计的金额。
    区块时间缺失时 block_timestamp 为 None。没有可解析的转账时返回空列表。
    省略交易列表视为空列表，显式传入其他类型时抛出 ValueError。
    """
    usdt_contracts = extra_usdt_contracts | {usdt_contract}
    block_time = _block_timestamp(block)
    events = []
    for tx_id, event_index, contract_type, value in iter_successful_contracts(block):
        transfer = parse_transfer_contract(contract_type, value, usdt_contracts)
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
        if contract_type not in {"TriggerSmartContract", "AccountPermissionUpdateContract", "TransferAssetContract"}:
            continue
        owner_address = parse_hex_address(value.get("owner_address"))
        if not owner_address:
            continue
        addresses = [owner_address]
        if contract_type == "TransferAssetContract":
            alert_type = TronAlert.Type.TRC10_TRANSFER
            state = parse_trc10_transfer(owner_address, value)
            if state is None:
                continue
            if state["to_address"] != owner_address:
                addresses.append(state["to_address"])
        elif contract_type == "TriggerSmartContract":
            state = parse_approval(owner_address, value)
            if state is None:
                continue
            alert_type = TronAlert.Type.AUTHORIZATION_CHANGED
        else:
            alert_type = TronAlert.Type.PERMISSION_CHANGED
            state = _permission_update_state(value)
            if state is None:
                continue
        for address in addresses:
            alerts.append({
                "alert_type": alert_type,
                "address_value": address,
                "block_number": block_number,
                "block_timestamp": block_time,
                "tx_id": tx_id,
                "event_index": event_index,
                "current_value": state,
            })
    return alerts


def _permission_update_state(value: dict[str, Any]) -> dict[str, Any] | None:
    actives = value.get("actives", [])
    if not isinstance(actives, list):
        return None
    roles = [value.get("owner"), *actives]
    if value.get("witness") is not None:
        roles.append(value["witness"])
    try:
        # 先校验原始数据，避免宽松的展示归一化把布尔值、小数或缺失字段变成有效权限。
        for role in roles:
            if not isinstance(role, dict) or snapshot_integer(role.get("threshold")) == 0:
                return None
            for field in ("id", "parent_id"):
                snapshot_integer(role.get(field, 0))
            keys = role.get("keys", [])
            if not isinstance(keys, list):
                return None
            for key in keys:
                if not isinstance(key, dict) or snapshot_integer(key.get("weight")) == 0:
                    return None
                address = key.get("address")
                if not isinstance(address, str) or not (parse_hex_address(address) or is_valid_tron_address(address)):
                    return None
        return normalize_permission_state(value)
    except (ValueError, OverflowError):
        return None


def scan_blocks(
    provider: TronBlockProvider, *, confirmations: int = DEFAULT_CONFIRMATIONS, batch_size: int | None = None,
    fetch_workers: int = 1, single_block: bool = False, stop_on_conflict: bool = False,
    should_stop: Callable[[], bool] | None = None,
    collect_recharges: bool = True,
    store: TronRedisStore | None = None,
    on_block_committed: Callable[[int, int], None] | None = None,
) -> dict[str, int | None]:
    """使用 provider 读取链头和区块，扫到本次链头减去 confirmations 的高度（含）。

    confirmations 默认和最小值均为零，直接扫到本次链头。目标高度为负时返回链头及全零计数。
    首次从目标高度开始。每轮待扫超过 50 块时直接处理目标区块，否则从 next_block 续扫。
    batch_size 限制本次成功提交的区块数，整数值最低为一，None 表示只受目标高度和停止信号约束。
    single_block 每轮最多请求一个待扫高度，游标被其他进程推进时也在本轮结束。
    常驻模式启用 stop_on_conflict，发现游标已推进时丢弃本轮剩余预取，下一轮重新判断积压。
    超过积压上限时，跳过的高度不补发通知。仅在目标区块成功提交后返回 skipped。
    should_stop 返回真时停止取下一块。on_block_committed 在每块提交后接收该区块高度和本次目标高度。
    关闭充值时仅处理普通监控，不记录商城专用凭证，也不跳过暂停中的固化检查游标。

    fetch_workers 仅用于可并发调用的 provider。每个请求读取一个高度，区块仍按高度逐块提交。
    事务外取块并读取配置。SQL 查询失败会中止当前区块并保留其待扫高度。
    提交时复核游标，将区块结果和游标原子写入。事件以交易哈希和合约索引去重。

    latest 是本次读取的链头高度，last_scanned_block 是游标记录的最近已提交高度，未知时为 None。
    scanned 是本次成功提交的区块数，events 是这些区块中解析出的全部转账数。
    matched 是命中监控地址或商城收款条件的转账数，包含已去重的匹配。alerts 和 notifications 分别是
    本次新增的告警与待发送通知数。
    """
    if store is None:
        store = get_tron_store()
    # 旧适配器只提供高度，仍按高度读取所有待扫块。
    if hasattr(type(provider), "get_scan_tip"):
        latest, tip = provider.get_scan_tip()
    else:
        latest, tip = provider.get_latest_block_number(), None
    target = latest - max(confirmations, 0)
    result = {"scanned": 0, "events": 0, "matched": 0, "alerts": 0, "notifications": 0}
    if target < 0:
        cursor = store.get("cursor", "mainnet")
        return {"latest": latest, "last_scanned_block": last_committed_height(cursor), **result}

    cursor = load_scan_cursor(store, target)
    # 包含目标块。上次提交 100 时，目标 150 仍从 101 续扫，目标 151 直接扫 151。
    jumping = target - cursor["next_block"] + 1 > MAX_SCAN_BACKLOG
    limit = 1 if single_block else batch_size
    if limit is not None:
        limit = max(limit, 1)
    workers = min(max(1, fetch_workers), MAX_FETCH_WORKERS)
    # 链头已包含完整交易时将其排除在预取窗口外，确认深度大于零时仍按目标高度取块。
    last_fetch = target - 1 if tip is not None and target == latest else target
    pending: dict[int, Future[dict[str, Any]]] = {}
    with ExitStack() as stack:
        executor = None
        if not jumping and workers > 1 and cursor["next_block"] < last_fetch and (limit is None or limit > 1):
            executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="tron-block")
            stack.callback(executor.shutdown, cancel_futures=True)
        while limit is None or result["scanned"] < limit:
            if should_stop is not None and should_stop():
                break
            expected_next_block = cursor["next_block"]
            number = target if jumping else expected_next_block
            if number > target:
                break
            if number == latest and tip is not None:
                block = tip
            elif executor is None:
                block = provider.get_block(number)
            else:
                if number not in pending:
                    for future in pending.values():
                        future.cancel()
                    end = min(number + workers, last_fetch + 1)
                    if limit is not None:
                        end = min(end, number + limit - result["scanned"])
                    pending = {height: executor.submit(provider.get_block, height) for height in range(number, end)}
                block = pending.pop(number).result()
            usdt_contract = getattr(provider, "usdt_contract", DEFAULT_USDT_CONTRACT)
            events = parse_block_transfers(
                block, number, usdt_contract, extra_usdt_contracts=SHOP_USDT_CONTRACTS if collect_recharges else frozenset(),
            )
            # 原生 TRX 的合约地址为空。商城额外接受的主网合约不扩大普通监听范围。
            monitored_contracts = {"", usdt_contract}
            alerts = parse_block_alerts(block, number)
            freeze_alerts, deferred = check_freeze_calls(
                provider, block, number, _block_timestamp(block), store,
            )
            freeze_delivery = prepare_freeze_delivery(freeze_alerts, provider)
            relevant_addresses = {alert["address_value"] for alert in alerts}
            resource_addresses = {alert["address_value"] for alert in alerts if alert["block_timestamp"] is not None}
            transfer_addresses = set()
            for event in events:
                if event["contract_address"] not in monitored_contracts:
                    continue
                addresses = (event["from_address"], event["to_address"])
                relevant_addresses.update(addresses)
                if event["block_timestamp"] is not None:
                    transfer_addresses.update(addresses)
            # SQL 配置在 WATCH 前求值，同一次区块提交的乐观重试共用该快照。
            monitored = eligible_addresses().in_bulk(sorted(relevant_addresses), field_name="address")
            subscriptions = load_block_subscriptions(
                {address.pk for value, address in monitored.items() if value in transfer_addresses},
                {address.pk for value, address in monitored.items() if value in resource_addresses},
            )
            resolve_revocations(provider, alerts, subscriptions)
            asset_groups = prepare_asset_groups(provider, events, subscriptions, monitored_contracts, block)
            shop_receipts = match_shop_receipts(events) if collect_recharges else ShopReceiptMatches()

            def commit(txn: TronRedisTransaction):
                current = txn.get("cursor", "mainnet")
                if current is None or not is_scan_cursor_established(current):
                    raise TronRedisUnavailable(CURSOR_LOST)
                if expected_next_block != current["next_block"]:
                    return current, None
                if jumping and collect_recharges:
                    skip_recharge_backlog(txn, number)
                now = timezone.now()
                updated_at = now.isoformat()
                defer_checks(txn, deferred, now)
                freeze_count, freeze_notices = write_freeze_alerts(
                    txn, freeze_alerts, updated_at, *freeze_delivery,
                )
                counts = _write_scanned_block(
                    txn, events, alerts, updated_at, monitored=monitored, subscriptions=subscriptions,
                    monitored_contracts=monitored_contracts, shop_receipts=shop_receipts, asset_groups=asset_groups,
                )
                updated = {"next_block": number + 1, "last_scanned_block": number, "updated_at": updated_at}
                txn.put("cursor", "mainnet", updated)
                return updated, (counts[0], counts[1] + freeze_count, counts[2] + freeze_notices)

            cursor, counts = store.atomic(commit)
            if counts is None:
                if single_block or jumping or stop_on_conflict:
                    break
                continue
            if jumping:
                result["skipped"] = number - expected_next_block
                jumping = False
            matched, created_alerts, notifications = counts
            result["scanned"] += 1
            result["events"] += len(events)
            result["matched"] += matched
            result["alerts"] += created_alerts
            result["notifications"] += notifications
            if on_block_committed is not None:
                on_block_committed(number, target)
    if should_stop is None or not should_stop():
        recovered, notices = retry_freeze_checks(provider, store)
        result["alerts"] += recovered
        result["notifications"] += notices
    return {"latest": latest, "last_scanned_block": last_committed_height(cursor), **result}


def _prior_events(txn: TronRedisTransaction, tx_id: str) -> tuple[list[int], set[int]]:
    bucket = txn.get("events_by_tx", tx_id)
    if bucket is None:
        return [], set()
    ids = bucket.get("event_ids")
    if not isinstance(ids, list) or not all(type(pk) is int and pk > 0 for pk in ids):
        raise TronRedisUnavailable("TRON 交易索引格式无效，请核对历史索引。")
    offsets = set()
    for pk in ids:
        event = txn.get("events", pk)
        if (
            not event or normalized_tx_id(event.get("tx_id")) != tx_id
            or type(event.get("event_index")) is not int or event["event_index"] < 0
            or type(event.get("id")) is not int or event["id"] != pk
        ):
            raise TronRedisUnavailable("TRON 交易索引与事件不符，请核对历史索引。")
        offsets.add(event["event_index"])
    return ids, offsets


def _same_tx_id(left: object, right: object) -> bool:
    left_normalized = normalized_tx_id(left)
    right_normalized = normalized_tx_id(right)
    if left_normalized is not None and right_normalized is not None:
        return left_normalized == right_normalized
    return left == right


def _indexed_record_id(
    txn: TronRedisTransaction,
    collection: str,
    keys: tuple[str, ...],
    *,
    tx_id: object,
    event_index: object,
    address: int | None = None,
    alert_type: object = None,
) -> int | None:
    """Validate an existing idempotency pointer before treating it as a replay."""
    found: int | None = None
    for key in keys:
        pointer = txn.get(collection, key)
        if pointer is None:
            continue
        identifier = pointer.get("id") if isinstance(pointer, dict) else None
        if type(identifier) is not int or identifier <= 0:
            raise TronRedisUnavailable(f"TRON {collection} 指针格式无效，请核对历史索引。")
        if found is not None and found != identifier:
            raise TronRedisUnavailable(f"TRON {collection} 指针冲突，请核对历史索引。")
        source = txn.get("events" if collection == "event_index" else "alerts", identifier)
        if not isinstance(source, dict) or type(source.get("id")) is not int or source["id"] != identifier:
            raise TronRedisUnavailable(f"TRON {collection} 指针与源记录不符，请核对历史索引。")
        if (
            not _same_tx_id(source.get("tx_id"), tx_id)
            or type(source.get("event_index")) is not int or source["event_index"] != event_index
        ):
            raise TronRedisUnavailable(f"TRON {collection} 指针与源记录不符，请核对历史索引。")
        if collection == "alert_index" and (
            type(source.get("address")) is not int or source["address"] != address
            or source.get("alert_type") != alert_type
        ):
            raise TronRedisUnavailable(f"TRON {collection} 指针与源记录不符，请核对历史索引。")
        found = identifier
    return found


def _write_scanned_block(
    txn: TronRedisTransaction, events: list[dict[str, Any]], alerts: list[dict[str, Any]], created_at: str, *,
    monitored: dict[str, TronAddress], subscriptions: dict[str, list[TronSubscription]],
    monitored_contracts: set[str], shop_receipts: ShopReceiptMatches, asset_groups: AssetGroups,
) -> tuple[int, int, int]:
    matched = 0
    transfer_notices = []
    prior: dict[str, tuple[list[int], set[int]]] = {}
    for event in events:
        monitored_transfer = event["contract_address"] in monitored_contracts and (
            event["from_address"] in monitored or event["to_address"] in monitored
        )
        event_key = (event["tx_id"], event["event_index"])
        if not monitored_transfer and event_key not in shop_receipts.observed:
            continue
        matched += 1
        keys = event_index_keys(event["tx_id"], event["event_index"])
        if _indexed_record_id(
            txn,
            "event_index",
            keys,
            tx_id=event["tx_id"],
            event_index=event["event_index"],
        ) is not None:
            continue
        tx_id = normalized_tx_id(event["tx_id"])
        if tx_id:
            # 旧版混合大小写的原键无法穷举。按交易索引直接核对已有合约，每笔只读一次。
            if tx_id not in prior:
                prior[tx_id] = _prior_events(txn, tx_id)
            event_ids, offsets = prior[tx_id]
            if event["event_index"] in offsets:
                continue
        event_id = txn.next_id("events")
        txn.put("events", event_id, {
            **event, "id": event_id, "created_at": created_at,
            "block_timestamp": _serialize_timestamp(event["block_timestamp"]),
        })
        txn.put("event_index", keys[0], {"id": event_id})
        if tx_id:
            event_ids.append(event_id)
            txn.put("events_by_tx", tx_id, {"event_ids": event_ids})
        if event_key in shop_receipts.automatic:
            queue_recharge_check(txn, event_id, created_at)
        if monitored_transfer:
            notices = build_transfer_notifications(txn, TronTransferEvent(id=event_id, **event), subscriptions)
            transfer_notices.extend((notice, event) for notice in notices)

    pending = merge_asset_notices(transfer_notices, asset_groups)
    created_alerts = 0
    for alert in alerts:
        address = monitored.get(alert["address_value"])
        if address is None:
            continue
        keys = alert_index_keys(address.pk, alert)
        if _indexed_record_id(
            txn,
            "alert_index",
            keys,
            tx_id=alert["tx_id"],
            event_index=alert["event_index"],
            address=address.pk,
            alert_type=alert["alert_type"],
        ) is not None:
            continue
        permission_changed = alert["alert_type"] == TronAlert.Type.PERMISSION_CHANGED
        previous = alert.get("previous_value", {})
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
        txn.put("alert_index", keys[0], {"id": alert_id})
        notices = build_chain_notifications(alert_id, alert, subscriptions.get(address.address, ()))
        pending.extend((notice, alert["tx_id"]) for notice in notices)
        created_alerts += 1
    notifications = queue_notifications(txn, transaction_notices(pending))
    return matched, created_alerts, notifications


def _serialize_timestamp(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None
