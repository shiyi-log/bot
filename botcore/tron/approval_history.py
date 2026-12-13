"""为取消授权提醒查找同一授权关系的上次成功调用。"""

import re
from collections.abc import Iterable
from http.client import HTTPException
from itertools import groupby
from time import monotonic
from typing import Any

from botcore.models import TronAlert, TronSubscription
from botcore.tron.block_transfers import APPROVE_METHOD_ID, iter_successful_contracts, parse_hex_address, parse_trc20_call
from botcore.tron.providers import TronBlockProvider
from botcore.tron.transaction_indexes import normalized_tx_id


_State = dict[str, str]
_Alert = dict[str, Any]
_HISTORY_SECONDS_PER_BLOCK = 6


def parse_approval(owner: str, value: dict[str, Any]) -> _State | None:
    """扫块和历史查询使用同一套标准 approve 参数校验。"""
    contract = parse_hex_address(value.get("contract_address"))
    call = parse_trc20_call(value.get("data"), APPROVE_METHOD_ID)
    if not owner or not contract or call is None:
        return None
    spender, amount = call
    return {
        "owner_address": owner, "contract_address": contract,
        "spender_address": spender, "amount_raw": str(amount),
    }


def approval_key(state: _State) -> tuple[str, str, str]:
    return state["owner_address"], state["contract_address"], state["spender_address"]


def _complete_transaction(row: dict) -> bool:
    # 缺失回执或合约时无法排除一次更近的授权，不能继续套用旧额度。
    results = row.get("ret")
    raw = row.get("raw_data")
    contracts = raw.get("contract") if isinstance(raw, dict) else None
    if not isinstance(results, list) or not results or not isinstance(contracts, list) or not contracts:
        return False
    for result in results:
        status = result.get("contractRet") if isinstance(result, dict) else None
        if not isinstance(status, str) or not status.strip():
            return False
    for contract in contracts:
        if not isinstance(contract, dict) or not isinstance(contract.get("type"), str) or not contract["type"]:
            return False
        if contract["type"] == "TriggerSmartContract":
            parameter = contract.get("parameter")
            value = parameter.get("value") if isinstance(parameter, dict) else None
            data = value.get("data") if isinstance(value, dict) else None
            if (
                not isinstance(data, str) or len(data) < 8 or len(data) % 2
                or not re.fullmatch(r"[0-9a-fA-F]+", data)
                or not parse_hex_address(value.get("owner_address"))
                or not parse_hex_address(value.get("contract_address"))
            ):
                return False
    return True


def _last_approval(rows: Iterable[dict], alert: _Alert) -> _State | None:
    key = approval_key(alert["current_value"])
    # 历史接口按时间倒序，同块内的不同交易没有可靠的先后次序。
    for _, transactions in groupby(rows, key=lambda row: int(row["block_timestamp"])):
        matched = None
        for row in transactions:
            height = row.get("blockNumber")
            if type(height) is not int or not 0 < height < alert["block_number"]:
                return None
            tx_id = normalized_tx_id(row.get("txID"))
            if not tx_id or tx_id == normalized_tx_id(alert["tx_id"]):
                return None
            if not _complete_transaction(row):
                return None
            latest = None
            for _, _, kind, value in iter_successful_contracts({"transactions": [row]}):
                if kind != "TriggerSmartContract":
                    continue
                previous = parse_approval(parse_hex_address(value.get("owner_address")), value)
                data = value.get("data")
                if previous is None and isinstance(data, str) and data[:8].lower() == APPROVE_METHOD_ID:
                    return None
                if previous and approval_key(previous) == key:
                    latest = previous
            if latest is not None:
                if matched is not None:
                    return None
                matched = latest
        if matched is not None:
            # 遇到上次清零必须停止，不能沿用已取消的更早额度。
            return matched
    return None


def resolve_revocations(
    provider: TronBlockProvider, alerts: list[_Alert], subscriptions: dict[str, list[TronSubscription]],
) -> None:
    """仅在入队前为生效中的资源订阅读取历史，Redis 事务重试与投递都复用本次结果。"""
    history = getattr(provider, "iter_prior_transactions", None)
    deadline = monotonic() + _HISTORY_SECONDS_PER_BLOCK
    seen: dict[tuple[str, str, str], _State] = {}
    for alert in alerts:
        if alert["alert_type"] != TronAlert.Type.AUTHORIZATION_CHANGED:
            continue
        state = alert["current_value"]
        owner = alert["address_value"]
        observed = alert["block_timestamp"]
        if observed is None or not any(
            sub.resource_started_at and sub.resource_started_at < observed for sub in subscriptions.get(owner, ())
        ):
            continue
        key = approval_key(state)
        previous = seen.get(key)
        seen[key] = state
        if state["amount_raw"] != "0":
            continue
        if previous is None and callable(history) and monotonic() < deadline:
            try:
                rows = history(owner, int(observed.timestamp() * 1000), deadline=deadline)
                previous = _last_approval(rows, alert)
            except (OSError, HTTPException, ValueError):
                # 历史补充失败仍然发送清零提醒，保留节点自身的限流退避。
                continue
        if previous is not None and previous["amount_raw"] != "0":
            alert["previous_value"] = previous
