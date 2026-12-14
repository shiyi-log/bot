"""只用主网固化交易和执行回执共同证实扫块发现的直接转账。"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from botcore.tron.addresses import hex_to_address, is_valid_tron_address
from botcore.tron.block_transfers import parse_transfer_contract
from botcore.tron.providers import DEFAULT_USDT_CONTRACT
from botcore.tron.transaction_indexes import normalized_tx_id


_TRANSFER_TOPIC = "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
_WORD = re.compile(r"[0-9a-fA-F]{64}")
_ADDRESS = re.compile(r"(?:41)?[0-9a-fA-F]{40}")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_TVM_FAILURES = {
    "REVERT", "BAD_JUMP_DESTINATION", "OUT_OF_MEMORY", "PRECOMPILED_CONTRACT", "STACK_TOO_SMALL",
    "STACK_TOO_LARGE", "ILLEGAL_OPERATION", "STACK_OVERFLOW", "OUT_OF_ENERGY", "OUT_OF_TIME",
    "JVM_STACK_OVER_FLOW", "UNKNOWN", "TRANSFER_FAILED", "INVALID_CODE",
}


class ConfirmedReceiptProvider(Protocol):
    """两次只读查询共享同一个单调时钟截止时间。"""

    def get_confirmed_transaction_receipt(self, tx_id: str, *, deadline: float) -> dict[str, Any]: ...

    def get_confirmed_transaction(self, tx_id: str, *, deadline: float) -> dict[str, Any]: ...


class UnmatchedReceipt(ValueError):
    """已固化交易明确失败或与候选转账冲突。"""


@dataclass(frozen=True)
class ConfirmedReceipt:
    tx_id: str
    event_index: int
    block_number: int
    block_timestamp: datetime
    currency: str
    contract_address: str
    from_address: str
    to_address: str
    amount_sun: int


def _successful(code: object, execution: object) -> bool:
    # 协议中成功的枚举拼作 SUCESS，值为 0，在节点 JSON 里通常省略。
    if code == "FAILED" or (isinstance(execution, str) and execution in _TVM_FAILURES):
        raise UnmatchedReceipt("链上交易执行失败。")
    return code in ("SUCESS", "SUCCESS") and execution == "SUCCESS"


def _block_time(info: dict[str, Any], event: Mapping[str, Any]) -> datetime | None:
    height, stamp = info.get("blockNumber"), info.get("blockTimeStamp")
    if type(height) is not int or not 0 < height < 1 << 63 or type(stamp) is not int or stamp <= 0:
        return None
    observed = event.get("block_timestamp")
    try:
        if isinstance(observed, str):
            observed = datetime.fromisoformat(observed)
        confirmed = _EPOCH + timedelta(milliseconds=stamp)
    except (ValueError, OverflowError):
        return None
    if not isinstance(observed, datetime) or observed.utcoffset() is None:
        return None
    # 零确认扫描后的区块重组可能改变同一交易的高度和时间。
    # 核验原文与日志后，由入账事务用固化时间重新检查付款窗口。
    return confirmed


def _direct_transfer(tx: dict[str, Any]) -> dict[str, Any] | None:
    results = tx.get("ret")
    raw = tx.get("raw_data")
    contracts = raw.get("contract") if isinstance(raw, dict) else None
    if not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], dict):
        return None
    if not isinstance(contracts, list) or len(contracts) != 1 or not isinstance(contracts[0], dict):
        return None
    if not _successful(results[0].get("ret", "SUCESS"), results[0].get("contractRet")):
        return None
    contract = contracts[0]
    parameter = contract.get("parameter")
    value = parameter.get("value") if isinstance(parameter, dict) else None
    if not isinstance(value, dict):
        return None
    kind = contract.get("type")
    if kind == "TriggerSmartContract":
        data = value.get("data")
        if not isinstance(data, str) or len(data) != 136:
            return None
    destination = "contract_address" if kind == "TriggerSmartContract" else "to_address"
    for field in ("owner_address", destination):
        if not isinstance(value.get(field), str) or not _ADDRESS.fullmatch(value[field]):
            return None
    return parse_transfer_contract(kind, value, frozenset({DEFAULT_USDT_CONTRACT}))


def _usdt_transfer_logged(info: dict[str, Any], transfer: dict[str, Any]) -> bool:
    """一笔直接调用只认标准 USDT 合约自身发出的唯一 Transfer 日志。"""
    if "contract_address" in info:
        contract = info["contract_address"]
        if not isinstance(contract, str) or not _ADDRESS.fullmatch(contract):
            return False
        if hex_to_address(contract) != DEFAULT_USDT_CONTRACT:
            raise UnmatchedReceipt("固化回执合约地址与 USDT 不一致。")
    logs = info.get("log")
    if not isinstance(logs, list):
        return False
    found = False
    for log in logs:
        if not isinstance(log, dict):
            return False
        address, topics = log.get("address"), log.get("topics")
        if not isinstance(address, str) or not _ADDRESS.fullmatch(address) or not isinstance(topics, list):
            return False
        if hex_to_address(address) != DEFAULT_USDT_CONTRACT or not topics:
            continue
        if not isinstance(topics[0], str) or topics[0].lower() != _TRANSFER_TOPIC:
            continue
        data = log.get("data")
        if len(topics) != 3 or not all(isinstance(s, str) and _WORD.fullmatch(s) for s in (*topics[1:], data)):
            return False
        if not all(s.startswith("0" * 24) for s in topics[1:]):
            return False
        if (
            found or hex_to_address(topics[1][24:]) != transfer["from_address"]
            or hex_to_address(topics[2][24:]) != transfer["to_address"]
            or int(data, 16) != transfer["amount_sun"]
        ):
            raise UnmatchedReceipt("USDT 转账日志不唯一或与转账调用不一致。")
        found = True
    return found


def verify_confirmed_receipt(
    provider: ConfirmedReceiptProvider, event: Mapping[str, Any], *, deadline: float,
) -> ConfirmedReceipt | None:
    """未固化或证据不全返回空，明确冲突抛 UnmatchedReceipt，网络错误交给调用方重试。"""
    tx_id = normalized_tx_id(event.get("tx_id"))
    if (
        tx_id is None or type(event.get("event_index")) is not int or event["event_index"] != 0
        or type(event.get("block_number")) is not int or event["block_number"] <= 0
        or type(event.get("amount_sun")) is not int or not 0 < event["amount_sun"] < 1 << 63
        or not all(
            isinstance(event.get(key), str) and is_valid_tron_address(event[key])
            for key in ("from_address", "to_address")
        )
        or event["from_address"] == event["to_address"]
        or (event.get("currency"), event.get("contract_address")) not in (("TRX", ""), ("USDT", DEFAULT_USDT_CONTRACT))
    ):
        return None

    info = provider.get_confirmed_transaction_receipt(tx_id, deadline=deadline)
    if not isinstance(info, dict) or normalized_tx_id(info.get("id")) != tx_id:
        return None
    timestamp = _block_time(info, event)
    if timestamp is None:
        return None
    receipt = info.get("receipt")
    # 普通 TRX 不执行 TVM，通常只有带宽信息；智能合约必须明确执行成功。
    default = "SUCCESS" if event["currency"] == "TRX" else None
    execution = receipt.get("result", default) if isinstance(receipt, dict) else None
    if not _successful(info.get("result", "SUCESS"), execution):
        return None

    tx = provider.get_confirmed_transaction(tx_id, deadline=deadline)
    if not isinstance(tx, dict) or normalized_tx_id(tx.get("txID")) != tx_id:
        return None
    transfer = _direct_transfer(tx)
    if transfer is None:
        return None
    if any(event.get(key) != value for key, value in transfer.items()):
        raise UnmatchedReceipt("固化交易与扫块转账不一致。")
    if transfer["currency"] == "USDT" and not _usdt_transfer_logged(info, transfer):
        return None
    return ConfirmedReceipt(tx_id, 0, info["blockNumber"], timestamp, **transfer)
