"""离线核对历史链上记录，仅为已有来源补齐 Redis 索引。"""

from collections import Counter, defaultdict
from collections.abc import Callable
from itertools import islice

from botcore.commerce.chain_receipts import is_shop_receipt
from botcore.commerce.recharges import ObservedRechargeReceipt, RechargeError, ShopRechargeRequest
from botcore.models import TronAlert
from botcore.tron.redis_store import TronRedisStore, TronRedisTransaction
from botcore.tron.transaction_indexes import alert_index_keys, event_index_keys, normalized_tx_id


_BATCH_SIZE = 100


def _valid_source_id(field: str, row: dict) -> bool:
    return type(row.get("id")) is int and row["id"] > 0 and str(row["id"]) == field


def _group(collection: str, row: dict) -> str | None:
    """独立确定分组，编号损坏的来源也不能让同键的其他记录成为唯一候选。"""
    tx_id = normalized_tx_id(row.get("tx_id"))
    if collection == "events":
        return tx_id
    if (
        tx_id is None or type(row.get("event_index")) is not int or row["event_index"] < 0
        or type(row.get("address")) is not int or row["address"] <= 0
        or row.get("alert_type") not in (
            TronAlert.Type.PERMISSION_CHANGED, TronAlert.Type.AUTHORIZATION_CHANGED, TronAlert.Type.TRC10_TRANSFER,
            TronAlert.Type.USDT_FREEZE_PROPOSED, TronAlert.Type.USDT_FROZEN,
            TronAlert.Type.USDT_FREEZE_PENDING,
        )
    ):
        return None
    return alert_index_keys(row["address"], row)[0]


def _ids(identifiers) -> str:
    return ",".join(str(pk) for pk in sorted(identifiers))


def _check_batch(
    txn: TronRedisTransaction, collection: str, groups: list[tuple[str, set[int]]], *, apply: bool,
) -> tuple[Counter, list[str]]:
    changes = Counter()
    issues = []

    def check_pointer(index: str, keys: tuple[str, ...], ids: set[int]) -> None:
        if len(ids) != 1:
            issues.append(f"{index} 来源冲突，记录编号 {_ids(ids)}。")
            return
        identifier, = ids
        entries = [txn.get(index, key) for key in keys]
        for entry in entries:
            if entry is not None and (type(entry.get("id")) is not int or entry["id"] != identifier):
                issues.append(f"{index} 指向冲突，记录编号 {identifier}。")
                return
        if entries[0] is None:
            changes[index] += 1
            if apply:
                txn.put(index, keys[0], {"id": identifier})

    for group, ids in groups:
        # 事务重试时复核每个来源和现有索引。变更中的分组留给停写后再次检查。
        rows = {}
        for pk in ids:
            row = txn.get(collection, pk)
            if row is None or not _valid_source_id(str(pk), row) or _group(collection, row) != group:
                issues.append(f"{collection} 来源已变化，记录编号 {pk}。")
                break
            if collection == "events":
                try:
                    ObservedRechargeReceipt.from_redis(row, group)
                except RechargeError:
                    issues.append(f"事件 #{pk} 的凭证格式无效，跳过整笔交易。")
                    break
            rows[pk] = row
        if len(rows) != len(ids):
            continue
        if collection == "alerts":
            alert = next(iter(rows.values()))
            check_pointer("alert_index", alert_index_keys(alert["address"], alert), ids)
            continue

        contracts = defaultdict(set)
        for pk, event in rows.items():
            contracts[event["event_index"]].add(pk)
        for offset, sources in contracts.items():
            event = rows[next(iter(sources))]
            check_pointer("event_index", event_index_keys(event["tx_id"], offset), sources)

        bucket = txn.get("events_by_tx", group)
        existing = [] if bucket is None else bucket.get("event_ids")
        if (
            not isinstance(existing, list)
            or any(type(pk) is not int or pk not in ids for pk in existing)
            or len(set(existing)) != len(existing)
        ):
            issues.append(f"events_by_tx 指向冲突，记录编号 {_ids(ids)}。")
            continue
        # 保留历史顺序和全部证据。冲突合约的多个编号也需可见，防止审核误用唯一候选。
        if missing := sorted(ids.difference(existing)):
            changes["events_by_tx"] += 1
            if apply:
                txn.put("events_by_tx", group, {**(bucket or {}), "event_ids": [*existing, *missing]})
    return changes, issues


def repair_tron_indexes(store: TronRedisStore, *, apply: bool, report: Callable[[str], None]) -> Counter:
    """按交易或告警键聚合来源编号，避免跨页重复记录被先到的一个占用。"""
    pending = defaultdict(list)
    for pk, tx_id, address in ShopRechargeRequest.objects.filter(
        status=ShopRechargeRequest.Status.PENDING, expected_amount_sun__isnull=True,
    ).values_list("pk", "tx_id", "receiving_address").iterator():
        pending[normalized_tx_id(tx_id), address].append(pk)

    changes = Counter()
    for collection in ("events", "alerts"):
        groups = defaultdict(set)
        invalid_groups = set()
        for field, row in store.scan_records(collection, count=_BATCH_SIZE):
            tx_id = normalized_tx_id(row.get("tx_id"))
            if not tx_id:
                # 资源提醒没有 TXID；旧版的非哈希标识保留区分大小写的原索引。
                continue
            group = _group(collection, row)
            if group is None:
                report(f"{collection} 来源格式无效，跳过该记录。")
                continue
            if not _valid_source_id(field, row):
                invalid_groups.add(group)
                action = "跳过整笔交易" if collection == "events" else "跳过同键告警"
                report(f"{collection} 来源编号无效，{action}。")
                continue
            if collection == "events":
                try:
                    receipt = ObservedRechargeReceipt.from_redis(row, group)
                except RechargeError:
                    invalid_groups.add(group)
                    report(f"事件 #{row['id']} 的凭证格式无效，跳过整笔交易。")
                    continue
                if pending and is_shop_receipt(
                    receipt.currency, receipt.contract_address, receipt.amount_sun, receipt.from_address, receipt.to_address,
                ):
                    pending.pop((group, receipt.to_address), None)
            groups[group].add(row["id"])

        # 同键来源可能分布在不同扫描页，汇总后统一排除。
        for group in invalid_groups:
            groups.pop(group, None)
        candidates = iter(groups.items())
        while batch := list(islice(candidates, _BATCH_SIZE)):
            counts, issues = store.atomic(lambda txn: _check_batch(txn, collection, batch, apply=apply))
            changes.update(counts)
            for issue in issues:
                report(issue)

    for requests in pending.values():
        for pk in requests:
            report(f"待审核申请 #{pk} 缺少匹配的扫块凭证。")
    return changes
