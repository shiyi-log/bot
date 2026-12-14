"""按订阅、交易和收付款双方合并同笔资产变化，不拼接独立的地址采样。"""

from collections import defaultdict
from http.client import HTTPException
from time import monotonic
from typing import Any

from botcore.models import TronSubscription
from botcore.tron.notification_events import RESOURCE_METRICS, transfer_direction, transfer_matches
from botcore.tron.providers import TronBlockProvider
from botcore.tron.transaction_indexes import normalized_tx_id


_Record = dict[str, Any]
_Group = tuple[int, str, str, str]
AssetGroups = dict[_Group, _Record]
_BLOCK_LOOKUP_SECONDS = 8
_READ_ERRORS = (HTTPException, OSError, ValueError)


def _usage(receipt: object, event: _Record) -> dict[str, int]:
    """只使用发起人实际消耗的资源，忽略费用、合约方消耗及总能量。"""
    if (
        not isinstance(receipt, dict)
        or normalized_tx_id(receipt.get("id")) != normalized_tx_id(event["tx_id"])
        or receipt.get("blockNumber") != event["block_number"]
        or receipt.get("blockTimeStamp") != int(event["block_timestamp"].timestamp() * 1000)
        or receipt.get("result", "SUCCESS") != "SUCCESS"
    ):
        return {}
    details = receipt.get("receipt")
    if not isinstance(details, dict) or details.get("result", "SUCCESS") != "SUCCESS":
        return {}
    resources = {}
    for field, key in (("energy_available", "energy_usage"), ("bandwidth_available", "net_usage")):
        value = details.get(key)
        if type(value) is int and 0 < value < 1 << 63:
            resources[field] = value
    return resources


def prepare_asset_groups(
    provider: TronBlockProvider, events: list[_Record], subscriptions: dict[str, list[TronSubscription]],
    contracts: set[str], block: _Record,
) -> AssetGroups:
    """所有网络查询在 Redis 事务前完成，多个订阅按相同的交易回执各自过滤。"""
    transfers = defaultdict(list)
    matches = defaultdict(list)
    owners = {}
    for event in events:
        tx_id = normalized_tx_id(event["tx_id"])
        if not tx_id or not event["block_timestamp"]:
            continue
        sender, recipient = event["from_address"], event["to_address"]
        transfers[tx_id].append((sender, recipient))
        if event["contract_address"] not in contracts:
            continue
        for address in dict.fromkeys((sender, recipient)):
            direction = transfer_direction(address, sender, recipient)
            for sub in subscriptions.get(address, ()):
                if (
                    sub.transfer_started_at and sub.transfer_started_at < event["block_timestamp"]
                    and transfer_matches(sub, direction, event["currency"], event["amount_sun"])
                ):
                    group = (sub.pk, tx_id, sender, recipient)
                    matches[group].append(event)
                    owners[group] = (address, sub)

    if not matches:
        return {}
    # TRC10 及未监听的合约也可能向第三方转账。只有全部合约均解析为同一收付对才分配整笔消耗。
    single_pair = set()
    seen = set()
    for tx in block.get("transactions", []):
        if not isinstance(tx, dict):
            continue
        tx_id = normalized_tx_id(tx.get("txID"))
        parsed = transfers.get(tx_id)
        if not parsed:
            continue
        if tx_id in seen:
            single_pair.discard(tx_id)
            continue
        seen.add(tx_id)
        raw = tx.get("raw_data")
        calls = raw.get("contract") if isinstance(raw, dict) else None
        if isinstance(calls, list) and len(set(parsed)) == 1 and len(parsed) == len(calls):
            single_pair.add(tx_id)
    read_receipt = getattr(provider, "get_transaction_receipt", None)
    read_available = getattr(provider, "get_transaction_availability", None)
    read_balances = getattr(provider, "get_transaction_balances", read_available)
    deadline = monotonic() + _BLOCK_LOOKUP_SECONDS
    usages = {}
    resources_by_group = {}
    needs_resources = set()
    for group, matched in matches.items():
        _, tx_id, sender, recipient = group
        address, sub = owners[group]
        event = matched[0]
        resources = {}
        # 多对收付款方无法分摊整笔交易消耗，收款方也不能套用发送方的资源。
        if (
            address == sender and sender != recipient and tx_id in single_pair and callable(read_receipt)
            and sub.resource_started_at and sub.resource_started_at < event["block_timestamp"]
        ):
            if tx_id not in usages:
                usages[tx_id] = {}
                if monotonic() < deadline:
                    try:
                        usages[tx_id] = _usage(read_receipt(tx_id, deadline=deadline), event)
                    except _READ_ERRORS:
                        pass
            resources = {
                field: value for field, value in usages[tx_id].items()
                if value >= getattr(sub, RESOURCE_METRICS[field][1])
            }
        resources_by_group[group] = resources
        if resources:
            needs_resources.add((address, tx_id))

    # 同一地址可能同时有纯转账和资源订阅，先确定是否需要资源，再共享同笔查询和超时预算。
    snapshots = {}
    groups = {}
    for group, matched in matches.items():
        _, tx_id, sender, recipient = group
        address, _ = owners[group]
        resources = resources_by_group[group]
        key = (address, tx_id)
        if key not in snapshots:
            snapshots[key] = {}
            reader = read_available if key in needs_resources and callable(read_available) else read_balances
            if callable(reader) and monotonic() < deadline:
                try:
                    values = reader(address, tx_id, matched[0]["block_number"], deadline=deadline)
                    if isinstance(values, dict):
                        snapshots[key] = values
                except _READ_ERRORS:
                    pass
        available = {
            field: value for field, value in snapshots[key].items()
            if (field in ("TRX", "USDT") or field in resources) and type(value) is int and 0 <= value < 1 << 63
        }
        if sender != recipient and (len(matched) > 1 or resources):
            groups[group] = {"asset_usage": resources, "asset_available": available}
        elif available:
            groups[group] = {"asset_available": available}
    return groups


def merge_asset_notices(items: list[tuple[_Record, _Record]], groups: AssetGroups) -> list[tuple[_Record, str]]:
    """只合并本次实际新增的通知。保留原始事件、日累计和每个来源的去重索引。"""
    notices = []
    grouped = {}
    for notice, event in items:
        key = (
            notice["subscription_id"], normalized_tx_id(event["tx_id"]),
            event["from_address"], event["to_address"],
        )
        assets = groups.get(key, {})
        if "asset_usage" not in assets:
            notices.append(({**notice, **assets}, event["tx_id"]))
            continue
        if key not in grouped:
            grouped[key] = {**notice, **assets, "asset_event_ids": []}
            notices.append((grouped[key], event["tx_id"]))
        grouped[key]["asset_event_ids"].append(notice["source_id"])
    return notices


def transaction_notices(items: list[tuple[_Record, str]]) -> list[_Record]:
    """同一订阅同一哈希只领一次投递租约，不同收付款方和不同类型各保留独立段落。"""
    notices = []
    grouped = {}
    for notice, raw_id in items:
        tx_id = normalized_tx_id(raw_id)
        if not tx_id:
            notices.append(notice)
            continue
        key = (notice["subscription_id"], tx_id)
        if key not in grouped:
            grouped[key] = notice
            notices.append(notice)
            continue
        primary = grouped[key]
        primary["group_tx_id"] = tx_id
        part = {k: notice[k] for k in (
            "kind", "source_id", "text", "alert_type", "daily_totals", "asset_event_ids", "asset_usage", "asset_available",
        ) if k in notice}
        primary.setdefault("tx_parts", []).append(part)
    return notices
