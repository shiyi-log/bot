"""在主扫块事务外核对 USDT 管理多签回执，在同一 Redis 仓储内关联两阶段告警。"""

from datetime import datetime, timedelta
from http.client import HTTPException
from time import monotonic
from typing import Any

from django.utils import timezone

from botcore.models import TronAddress, TronAlert, TronSubscription
from botcore.tron.addresses import is_valid_tron_address
from botcore.tron.notification_events import build_chain_notifications, load_block_subscriptions, queue_notifications
from botcore.tron.providers import TronBlockProvider
from botcore.tron.redis_store import TronRedisStore, TronRedisTransaction, TronRedisUnavailable
from botcore.tron.subscriptions import eligible_addresses
from botcore.tron.transaction_indexes import alert_index_keys, normalized_tx_id
from botcore.tron.usdt_freeze import MULTISIG_ADDRESS, freeze_candidates, multisig_proposal_reference, receipt_alerts


_RETRY_DELAYS = (2, 5, 15, 60, 300)
_RECEIPT_BUDGET = 3
_Record = dict[str, Any]


def _proposal_key(proposal_id: str) -> str:
    return f"{MULTISIG_ADDRESS}:{proposal_id}"


def _verify(
    provider: TronBlockProvider, check: _Record, deadline: float, store: TronRedisStore,
    proposal_targets: dict[str, str],
) -> list[_Record] | None:
    """空列表表示回执已核对但没有目标事件，None 表示需重试。"""
    if monotonic() >= deadline:
        return None
    value = {"contract_address": MULTISIG_ADDRESS, "data": check["data"]}
    if "submission_ordinal" in check:
        value["_submission_ordinal"] = check["submission_ordinal"]
        value["_submission_count"] = check["submission_count"]
    # 提交回执可能刚在本轮恢复，或由另一进程先行核验。保留任务原文用于提交时比对。
    if proposal_id := multisig_proposal_reference(value):
        link = store.get("freeze_proposals", _proposal_key(proposal_id))
        target = (link or {}).get("target_address")
        if link is not None and (not isinstance(target, str) or not is_valid_tron_address(target)):
            raise TronRedisUnavailable("USDT 提案索引中的目标地址无效。")
        target = proposal_targets.get(proposal_id) or target
        if target:
            check["target_address"] = target
    try:
        receipt = provider.get_transaction_receipt(check["tx_id"], deadline=deadline)
        result = receipt_alerts(
            check["tx_id"], check["event_index"], value, receipt,
            check["block_number"], datetime.fromisoformat(check["block_timestamp"]),
            expected_target=check.get("target_address"),
        )
    except (HTTPException, OSError, ValueError):
        return None
    for alert in result:
        proposal_targets[alert["current_value"]["proposal_id"]] = alert["address_value"]
    return result


def check_freeze_calls(
    provider: TronBlockProvider, block: _Record, height: int, stamp: datetime | None, store: TronRedisStore,
):
    """只为命中管理多签的交易读取回执。暂时不可核验时不阻断其他交易。"""
    alerts, deferred = [], []
    proposal_targets: dict[str, str] = {}
    deadline = monotonic() + _RECEIPT_BUDGET
    for tx_id, index, value in freeze_candidates(block):
        if stamp is None:
            raise ValueError("USDT 管理多签候选缺少区块时间。")
        check = {
            "tx_id": tx_id.lower(), "event_index": index, "data": value["data"],
            "block_number": height, "block_timestamp": stamp.isoformat(),
        }
        if type(value.get("_submission_ordinal")) is int:
            check["submission_ordinal"] = value["_submission_ordinal"]
            check["submission_count"] = value["_submission_count"]
        result = _verify(provider, check, deadline, store, proposal_targets)
        if result is None:
            deferred.append(check)
        else:
            alerts.extend(result)
    return alerts, deferred


def _check_key(check: _Record) -> str:
    return f"{check['tx_id']}:{check['event_index']}"


def defer_checks(txn: TronRedisTransaction, checks: list[_Record], now: datetime) -> None:
    for check in checks:
        key = _check_key(check)
        if txn.get("freeze_check_index", key) is not None:
            continue
        pk = txn.next_id("freeze_checks")
        txn.put("freeze_checks", pk, {
            **check, "id": pk, "attempts": 0,
            "next_attempt_at": (now + timedelta(seconds=_RETRY_DELAYS[0])).isoformat(),
        })
        txn.put("freeze_check_index", key, {"id": pk})


def write_freeze_alerts(
    txn: TronRedisTransaction, alerts: list[_Record], created_at: str,
    monitored: dict[str, TronAddress], subscriptions: dict[str, list[TronSubscription]],
) -> tuple[int, int]:
    """提案索引也记录先到的执行结果，迟到的提案只补历史，不发过时预警。"""
    count = 0
    pending = []
    for alert in alerts:
        address = monitored.get(alert["address_value"])
        if address is None:
            continue
        keys = alert_index_keys(address.pk, alert)
        if any(txn.get("alert_index", key) is not None for key in keys):
            continue
        state = alert["current_value"]
        key = _proposal_key(state["proposal_id"])
        link = txn.get("freeze_proposals", key) or {}
        if link and link.get("target_address") != address.address:
            raise TronRedisUnavailable("同一 USDT 提案关联了不同冻结目标。")
        proposed = alert["alert_type"] == TronAlert.Type.USDT_FREEZE_PROPOSED
        stage, other = ("submission", "execution") if proposed else ("execution", "submission")
        if stage in link:
            continue
        pk = txn.next_id("alerts")
        record = {
            **alert, "id": pk, "created_at": created_at, "address": address.pk,
            "address_label": address.label, "block_timestamp": alert["block_timestamp"].isoformat(),
            "previous_value": {},
        }
        if other in link:
            prior = txn.get("alerts", link[other])
            if (
                not prior or prior.get("address_value") != address.address
                or prior.get("current_value", {}).get("proposal_id") != state["proposal_id"]
                or not normalized_tx_id(prior.get("tx_id"))
            ):
                raise TronRedisUnavailable("USDT 提案索引与告警记录不一致。")
            submission, execution = (record, prior) if proposed else (prior, record)
            submission["resolved_by_tx_id"] = execution["tx_id"]
            execution["current_value"] = {
                **execution["current_value"], "submission_tx_id": submission["tx_id"],
            }
            txn.put("alerts", link[other], prior)
        txn.put("freeze_proposals", key, {**link, "target_address": address.address, stage: pk})
        txn.put("alerts", pk, record)
        txn.put("alert_index", keys[0], {"id": pk})
        count += 1
        if not record.get("resolved_by_tx_id"):
            pending.extend(build_chain_notifications(pk, alert, subscriptions.get(address.address, ())))
    # 同块内的提交和执行可能属于不同交易，整块核对完成后再决定是否入队。
    notices = [
        item for item in pending
        if item["alert_type"] != TronAlert.Type.USDT_FREEZE_PROPOSED
        or not txn.get("alerts", item["source_id"]).get("resolved_by_tx_id")
    ]
    return count, queue_notifications(txn, notices)


def retry_freeze_checks(provider: TronBlockProvider, store: TronRedisStore) -> tuple[int, int]:
    """每轮限量核验，读取期间即使另一进程已经完成，提交时也不会重复发通知。"""
    now = timezone.now()
    deadline = monotonic() + _RECEIPT_BUDGET
    checked = []
    proposal_targets: dict[str, str] = {}
    for pk in store.due_freeze_checks(now, 8):
        if monotonic() >= deadline:
            break
        check = store.get("freeze_checks", pk)
        # 另一进程可能在读取到期索引之后已经核验完毕并移除了任务。
        if check is None:
            continue
        if check.get("id") != pk or not normalized_tx_id(check.get("tx_id")):
            raise TronRedisUnavailable("USDT 提案回执任务与索引不一致。")
        if datetime.fromisoformat(check["next_attempt_at"]) <= now:
            checked.append((check, _verify(provider, check.copy(), deadline, store, proposal_targets)))
    if not checked:
        return 0, 0
    targets = {item["address_value"] for _, result in checked for item in result or ()}
    monitored = eligible_addresses().in_bulk(sorted(targets), field_name="address")
    ids = {address.pk for address in monitored.values()}
    subscriptions = load_block_subscriptions(ids, ids)
    finished = timezone.now()

    def commit(txn):
        alerts = []
        for check, result in checked:
            pk = check["id"]
            current = txn.get("freeze_checks", pk)
            if current != check:
                continue
            if datetime.fromisoformat(current["next_attempt_at"]) > finished:
                continue
            if txn.get("freeze_check_index", _check_key(check)) != {"id": pk}:
                raise TronRedisUnavailable("USDT 回执核验任务索引不匹配。")
            if result is None:
                attempts = check["attempts"] + 1
                delay = _RETRY_DELAYS[min(attempts, len(_RETRY_DELAYS) - 1)]
                txn.put("freeze_checks", pk, {
                    **check, "attempts": attempts,
                    "next_attempt_at": (finished + timedelta(seconds=delay)).isoformat(),
                })
            else:
                txn.delete("freeze_checks", pk)
                txn.delete("freeze_check_index", _check_key(check))
                alerts.extend(result)
        return write_freeze_alerts(txn, alerts, finished.isoformat(), monitored, subscriptions)

    return store.atomic(commit)
