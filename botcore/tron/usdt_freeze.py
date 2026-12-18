"""只读解析 TRON 主网 USDT 管理多签的冻结提案和实际冻结日志。"""

import re
from datetime import datetime
from typing import Any

from botcore.tron.addresses import hex_to_address, is_valid_tron_address
from botcore.tron.block_transfers import iter_successful_contracts
from botcore.tron.contracts import DEFAULT_USDT_CONTRACT
from botcore.tron.transaction_indexes import normalized_tx_id


MULTISIG_ADDRESS = "TBPxhVAsuzoFnKyXtc1o2UySEydPHgATto"
_SUBMIT = "c6427474"
_CONFIRM = "c01a8c84"
_EXECUTE = "ee22610b"
_ADD_BLACKLIST = "0ecb93c0"
_SUBMISSION = "c0ba8fe4b176c1714197d43b9cc6bcf797a4a7461c5fe8d0ef6e184ae7601e51"
_EXECUTION = "33e13ecb54c3076d8e8bb8c2881800a4d972b792045ffae98fdf46df365fed75"
_ADDED_BLACKLIST = "42e160154868087d6bfdc0ca23d96a1c1cfa32f1b72ba9ba27b69b98a0d819dc"
_HEX = re.compile(r"[0-9a-fA-F]+")
_ADDRESS = re.compile(r"(?:41)?[0-9a-fA-F]{40}")


def _contract(value: object) -> str:
    if not isinstance(value, str):
        return ""
    if _ADDRESS.fullmatch(value):
        return hex_to_address(value)
    return value if is_valid_tron_address(value) else ""


def _address_word(word: str) -> str:
    # 已校验为 32 字节的十六进制字。兼容 ABI 地址中保留的 TRON 主网前缀。
    if word[:24] not in ("0" * 24, "0" * 22 + "41"):
        return ""
    return hex_to_address(word[24:])


def validate_multisig_input(contract: str, data: str) -> None:
    """已知多签调用的参数不完整时，要求按高度重新读取区块。"""
    if contract != MULTISIG_ADDRESS:
        return
    method = data[:8].lower()
    if method not in (_SUBMIT, _CONFIRM, _EXECUTE):
        return
    if len(data) % 2 or not _HEX.fullmatch(data):
        raise ValueError("多签调用数据不是完整十六进制内容。")
    if method in (_CONFIRM, _EXECUTE):
        if len(data) < 72:
            raise ValueError("多签调用缺少提案号。")
        return
    _submission_payload(data)


def _submission_payload(data: str) -> str:
    """提取动态 bytes 参数，不同提案可以有不同长度的调用数据。"""
    if len(data) < 264:
        raise ValueError("多签提交参数不完整。")
    offset = int(data[136:200], 16)
    start = 8 + 2 * offset
    if offset < 96 or offset % 32 or start + 64 > len(data):
        raise ValueError("多签调用偏移量无效。")
    size = int(data[start:start + 64], 16)
    if start + 64 + 64 * ((size + 31) // 32) > len(data):
        raise ValueError("多签内层调用被截断。")
    return data[start + 64:start + 64 + 2 * size]


def _call(value: dict[str, Any]) -> tuple[str, str] | None:
    """提交返回冻结目标，确认和执行返回原始提案号。"""
    data = value.get("data")
    if not isinstance(data, str) or len(data) < 72:
        return None
    method = data[:8].lower()
    if method not in (_SUBMIT, _CONFIRM, _EXECUTE) or _contract(value.get("contract_address")) != MULTISIG_ADDRESS:
        return None
    if len(data) % 2 or not _HEX.fullmatch(data):
        return None
    if method != _SUBMIT:
        return method, str(int(data[8:72], 16))

    # submitTransaction(address,uint256,bytes) 必须指向主网 USDT，金额为零。
    if _address_word(data[8:72]) != DEFAULT_USDT_CONTRACT or data[72:136] != "0" * 64:
        return None
    try:
        payload = _submission_payload(data)
    except ValueError:
        return None
    if len(payload) != 72 or payload[:8].lower() != _ADD_BLACKLIST:
        return None
    target = _address_word(payload[8:])
    return (method, target) if target else None


def multisig_proposal_reference(value: dict[str, Any]) -> str | None:
    """返回确认或执行调用引用的提案编号。"""
    call = _call(value)
    return call[1] if call and call[0] in (_CONFIRM, _EXECUTE) else None


def pending_freeze_target(value: dict[str, Any]) -> str | None:
    """待打包阶段只从多签提交的参数提取目标，确认和执行调用本身没有目标。"""
    call = _call(value)
    return call[1] if call and call[0] == _SUBMIT else None


def freeze_candidates(block: dict[str, Any]) -> list[tuple[str, int, dict[str, Any]]]:
    """筛出需要查询回执的多签调用，保留原合约下标。"""
    candidates = []
    submission_ordinals: dict[str, int] = {}
    for tx_id, index, kind, value in iter_successful_contracts(block):
        if kind != "TriggerSmartContract":
            continue
        data = value.get("data")
        if not isinstance(data, str) or data[:8].lower() not in (_SUBMIT, _CONFIRM, _EXECUTE):
            continue
        if not normalized_tx_id(tx_id):
            continue
        is_submission = (
            data[:8].lower() == _SUBMIT and _contract(value.get("contract_address")) == MULTISIG_ADDRESS
        )
        ordinal = submission_ordinals.get(tx_id, 0)
        if is_submission:
            submission_ordinals[tx_id] = ordinal + 1
        if _call(value):
            candidate = {**value, "_submission_ordinal": ordinal} if is_submission else value
            candidates.append((tx_id, index, candidate))
    for tx_id, _, candidate in candidates:
        if "_submission_ordinal" in candidate:
            candidate["_submission_count"] = submission_ordinals[tx_id]
    return candidates


def _indexed_logs(logs: list) -> dict[str, list]:
    """保留已核验日志顺序，允许一笔交易包含多个多签操作。"""
    found: dict[str, list] = {_SUBMISSION: [], _EXECUTION: [], _ADDED_BLACKLIST: []}
    pending_targets = []
    for log in logs:
        if not isinstance(log, dict) or not (issuer := _contract(log.get("address"))):
            raise ValueError("无效的多签交易日志地址。")
        topics = log.get("topics", [])
        if not isinstance(topics, list) or not all(
            isinstance(word, str) and len(word) == 64 and _HEX.fullmatch(word) for word in topics
        ):
            raise ValueError("无效的多签交易日志主题。")
        if not topics and issuer in (MULTISIG_ADDRESS, DEFAULT_USDT_CONTRACT):
            raise ValueError("官方合约日志缺少事件主题。")
        if not topics:
            continue
        topic = topics[0].lower()
        if not (
            (issuer == MULTISIG_ADDRESS and topic in (_SUBMISSION, _EXECUTION))
            or (issuer == DEFAULT_USDT_CONTRACT and topic == _ADDED_BLACKLIST)
        ):
            continue
        if len(topics) != 2 or log.get("data", "") != "":
            raise ValueError("多签交易日志结构不符。")
        if topic == _ADDED_BLACKLIST:
            target = _address_word(topics[1])
            if not target:
                raise ValueError("无效的 USDT 冻结目标。")
            pending_targets.append(target)
        else:
            proposal_id = str(int(topics[1], 16))
            if topic == _SUBMISSION:
                found[topic].append(proposal_id)
            else:
                if topic == _EXECUTION and len(pending_targets) > 1:
                    raise ValueError("多签执行与 USDT 冻结目标无法唯一关联。")
                target = pending_targets.pop(0) if pending_targets else None
                found[topic].append((proposal_id, target))
    found[_ADDED_BLACKLIST] = pending_targets
    return found


def receipt_alerts(
    tx_id: str, event_index: int, value: dict[str, Any], receipt: dict[str, Any],
    block_number: int, block_time: datetime, *, expected_target: str | None = None,
) -> list[dict[str, Any]]:
    """证据冲突或回执缺失时交由扫块器重试。普通确认与无冻结日志的执行不产生提醒。"""
    call = _call(value)
    if call is None:
        return []
    method, argument = call
    if (
        not isinstance(receipt, dict) or not normalized_tx_id(tx_id)
        or normalized_tx_id(receipt.get("id")) != normalized_tx_id(tx_id)
        or type(receipt.get("blockNumber")) is not int or receipt["blockNumber"] != block_number
        or not isinstance(block_time, datetime) or block_time.utcoffset() is None
        or ("blockTimeStamp" in receipt and (
            type(receipt["blockTimeStamp"]) is not int
            or receipt["blockTimeStamp"] != round(block_time.timestamp() * 1000)
        ))
        or ("contract_address" in receipt and _contract(receipt["contract_address"]) != MULTISIG_ADDRESS)
        or receipt.get("result", "SUCESS") not in ("SUCESS", "SUCCESS")
        or not isinstance(receipt.get("receipt"), dict) or receipt["receipt"].get("result") != "SUCCESS"
    ):
        raise ValueError("USDT 多签交易回执无效或与区块不符。")
    logs = receipt.get("log", [])
    if not isinstance(logs, list):
        raise ValueError("USDT 多签交易回执缺少日志。")
    if not logs:
        if method != _EXECUTE or expected_target:
            raise ValueError("USDT 多签交易回执缺少日志。")
        return []
    events = _indexed_logs(logs)
    submitted = method == _SUBMIT
    proposal_id = argument
    if submitted:
        submission_ids = events[_SUBMISSION]
        ordinal = value.get("_submission_ordinal", 0)
        if (
            len(submission_ids) != value.get("_submission_count", 1)
            or len(set(submission_ids)) != len(submission_ids)
            or type(ordinal) is not int or not 0 <= ordinal < len(submission_ids)
        ):
            raise ValueError("未找到可唯一关联的多签提案提交日志。")
        proposal_id = submission_ids[ordinal]

    executions = [target for execution_id, target in events[_EXECUTION] if execution_id == proposal_id]
    if len(executions) > 1:
        raise ValueError("多签提案存在重复执行日志。")
    target = executions[0] if executions else None
    if target is not None:
        if expected_target and target != expected_target:
            raise ValueError("USDT 冻结日志与已知提案目标不符。")
        if submitted and argument != target:
            raise ValueError("USDT 冻结日志与多签提案目标不符。")
    elif executions and (submitted or expected_target):
        # 执行或冻结日志关联不完整时重读回执，避免将其当作未执行结果。
        raise ValueError("多签显示提案已执行，但回执缺少 USDT 冻结事件。")
    elif events[_ADDED_BLACKLIST]:
        raise ValueError("USDT 冻结日志缺少对应的多签执行记录。")
    elif not submitted:
        return []

    address = target or argument
    return [{
        "alert_type": "usdt_frozen" if target else "usdt_freeze_proposed",
        "address_value": address,
        "block_number": block_number,
        "block_timestamp": block_time,
        "tx_id": tx_id,
        "event_index": event_index,
        "current_value": {
            "contract_address": DEFAULT_USDT_CONTRACT,
            "multisig_address": MULTISIG_ADDRESS,
            "target_address": address,
            "proposal_id": proposal_id,
            "submission_tx_id": tx_id if submitted else None,
        },
    }]
