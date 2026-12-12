"""解析扫块器的 TRX、标准 TRC20 转账和独立的 TRC10 资源告警。"""

import re
from collections.abc import Iterator
from typing import Any

from botcore.tron.addresses import hex_to_address


TRANSFER_METHOD_ID = "a9059cbb"
APPROVE_METHOD_ID = "095ea7b3"
TRON_TX_ID_PATTERN = re.compile(r"[0-9A-Fa-f]{64}", re.ASCII)
_ADDRESS_PADDING = {"0" * 24, "0" * 22 + "41"}
_HEX = re.compile(r"[0-9a-fA-F]+")
_DECIMAL_AMOUNT = re.compile(r"[0-9]{1,19}")
_MAX_INT64 = (1 << 63) - 1


def iter_successful_contracts(block: dict[str, Any]) -> Iterator[tuple[str, int, str, dict[str, Any]]]:
    """逐条产出成功交易的合约，并保留合约在交易里的原始索引。"""
    transactions = block.get("transactions", [])
    if not isinstance(transactions, list):
        raise ValueError("无效的 TRON 区块交易列表。")
    for tx in transactions:
        if not isinstance(tx, dict):
            continue
        tx_id = tx.get("txID")
        if not isinstance(tx_id, str) or not 1 <= len(tx_id) <= 128 or not tx_id.isprintable() or tx_id.strip() != tx_id:
            continue
        results = tx.get("ret")
        if not isinstance(results, list) or not results or any(
            not isinstance(result, dict) or str(result.get("contractRet", "")).upper() != "SUCCESS"
            for result in results
        ):
            continue
        raw_data = tx.get("raw_data")
        contracts = raw_data.get("contract") if isinstance(raw_data, dict) else None
        if not isinstance(contracts, list):
            continue
        for event_index, contract in enumerate(contracts):
            if not isinstance(contract, dict):
                continue
            contract_type = contract.get("type")
            parameter = contract.get("parameter")
            value = parameter.get("value") if isinstance(parameter, dict) else None
            if isinstance(contract_type, str) and isinstance(value, dict):
                yield tx_id, event_index, contract_type, value


def parse_hex_address(value: Any) -> str:
    return hex_to_address(value) if isinstance(value, str) else ""


def valid_trc10_numbers(token_id: object, amount_raw: object) -> bool:
    """TRC10 编号和原始数量都保留为十进制文本，不套用 TRX 或 USDT 的精度。"""
    if not isinstance(token_id, str) or len(token_id) < 7:
        return False
    return all(
        isinstance(value, str) and _DECIMAL_AMOUNT.fullmatch(value)
        and not value.startswith("0") and int(value) <= _MAX_INT64
        for value in (token_id, amount_raw)
    )


def parse_trc10_transfer(sender: str, value: dict[str, Any]) -> dict[str, str] | None:
    """解析直接的 TransferAssetContract，结果仅供告警，不生成商城转账凭证。"""
    name = value.get("asset_name")
    if not isinstance(name, str):
        return None
    if len(name) == 7:
        token_id = name
    else:
        # 默认区块响应将编号按 ASCII 字节转为十六进制。损坏或截断的编码不能当明文编号。
        if not 14 <= len(name) <= 38 or len(name) % 2 or not _HEX.fullmatch(name):
            return None
        try:
            token_id = bytes.fromhex(name).decode("ascii")
        except UnicodeDecodeError:
            return None
    amount = value.get("amount")
    if type(amount) is int and 0 < amount <= _MAX_INT64:
        amount = str(amount)
    recipient = parse_hex_address(value.get("to_address"))
    if not recipient or not valid_trc10_numbers(token_id, amount):
        return None
    return {"from_address": sender, "to_address": recipient, "token_id": token_id, "amount_raw": amount}


def parse_trc20_call(data: Any, method_id: str) -> tuple[str, int] | None:
    """解码 transfer 或 approve 共同使用的地址和 uint256 参数。"""
    if (
        not isinstance(data, str) or len(data) < 136 or len(data) % 2
        or data[:8].lower() != method_id or not _HEX.fullmatch(data)
    ):
        return None
    # 合约调用通常使用 20 字节 ABI 地址，也兼容带 41 网络前缀的节点表示。
    if data[8:32] not in _ADDRESS_PADDING:
        return None
    return hex_to_address(data[32:72]), int(data[72:136], 16)


def parse_transfer_contract(
    contract_type: str, value: dict[str, Any], usdt_contracts: frozenset[str],
) -> dict[str, Any] | None:
    """解析原生 TRX 和指定合约的转账，保留真实合约地址及精确最小单位。"""
    if contract_type == "TransferContract":
        currency = "TRX"
        contract_address = ""
        to_address = parse_hex_address(value.get("to_address"))
        amount = value.get("amount", 0)
        if isinstance(amount, str) and _DECIMAL_AMOUNT.fullmatch(amount):
            amount = int(amount)
    elif contract_type == "TriggerSmartContract":
        currency = "USDT"
        contract_address = parse_hex_address(value.get("contract_address"))
        if not contract_address or contract_address not in usdt_contracts:
            return None
        call = parse_trc20_call(value.get("data"), TRANSFER_METHOD_ID)
        if call is None:
            return None
        to_address, amount = call
    else:
        return None

    from_address = parse_hex_address(value.get("owner_address"))
    if not from_address or not to_address or type(amount) is not int or not 0 <= amount <= _MAX_INT64:
        return None
    return {
        "currency": currency,
        "contract_address": contract_address,
        "from_address": from_address,
        "to_address": to_address,
        "amount_sun": amount,
    }
