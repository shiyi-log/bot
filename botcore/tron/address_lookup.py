"""生成只读 TRON 地址查询的 Telegram 回复。"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, TypedDict

from django.utils import timezone

from botcore.tron.addresses import hex_to_address, is_valid_tron_address
from botcore.tron.normalization import normalize_account_permission_state, normalize_tron_resource_state
from botcore.tron.providers import TronAddressDetails, TronConfigurationError, configure_tron_provider

TELEGRAM_TEXT_LIMIT = 4096
TRON_RAW_AMOUNT_LIMIT = (1 << 256) - 1
TRONSCAN_URL = "https://tronscan.org/#"
TX_ID_PATTERN = re.compile(r"[0-9a-fA-F]{64}")
ACCOUNT_TYPES = {
    "normal": "普通账户", "0": "普通账户",
    "assetissue": "资产发行账户", "1": "资产发行账户",
    "contract": "合约账户", "2": "合约账户",
}


class AddressLookupReply(TypedDict):
    text: str
    reply_markup: dict[str, Any] | None


@dataclass(frozen=True)
class RecentTransfer:
    timestamp: datetime
    direction: str
    amount: int
    currency: str
    tx_id: str


def _unsigned_integer(value: Any) -> int | None:
    if isinstance(value, str) and len(value) <= 78 and value.isascii() and value.isdecimal():
        value = int(value)
    return value if type(value) is int and 0 <= value <= TRON_RAW_AMOUNT_LIMIT else None


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _objects(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _canonical_address(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return value if is_valid_tron_address(value) else hex_to_address(value)


def _direction(address: str, sender: Any, receiver: Any) -> str:
    incoming = _canonical_address(receiver) == address
    outgoing = _canonical_address(sender) == address
    if incoming and outgoing:
        return "自转账"
    if incoming:
        return "转入"
    return "转出" if outgoing else ""


def _timestamp(value: Any) -> datetime | None:
    milliseconds = _unsigned_integer(value)
    if not milliseconds:
        return None
    try:
        return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=milliseconds)
    except OverflowError:
        return None


def _local_time(value: datetime | None) -> str:
    return timezone.localtime(value).strftime("%Y-%m-%d %H:%M:%S %z") if value else "—"


def _amount(value: int) -> str:
    whole, fraction = divmod(value, 1_000_000)
    return f"{whole}.{fraction:06d}".rstrip("0").rstrip(".")


def _tx_id(value: Any) -> str:
    return value if isinstance(value, str) and TX_ID_PATTERN.fullmatch(value) else ""


def _usdt_transfers(address: str, contract: str, rows: list[dict[str, Any]]) -> list[RecentTransfer]:
    transfers = []
    for row in rows:
        token = _object(row.get("token_info"))
        if row.get("type", "Transfer") != "Transfer" or _canonical_address(token.get("address")) != contract:
            continue
        direction = _direction(address, row.get("from"), row.get("to"))
        timestamp = _timestamp(row.get("block_timestamp"))
        amount = _unsigned_integer(row.get("value"))
        if direction and timestamp is not None and amount is not None:
            transfers.append(RecentTransfer(
                timestamp, direction, amount, "USDT", _tx_id(row.get("transaction_id") or row.get("tx_id")),
            ))
    return transfers


def _trx_transfers(address: str, rows: list[dict[str, Any]]) -> list[RecentTransfer]:
    transfers = []
    for row in rows:
        raw_data = _object(row.get("raw_data"))
        timestamp = _timestamp(row.get("block_timestamp")) or _timestamp(raw_data.get("timestamp"))
        results = _objects(row.get("ret"))
        if timestamp is None or any(result.get("contractRet") != "SUCCESS" for result in results):
            continue
        for contract in _objects(raw_data.get("contract")):
            if contract.get("type") != "TransferContract":
                continue
            value = _object(_object(contract.get("parameter")).get("value"))
            direction = _direction(address, value.get("owner_address"), value.get("to_address"))
            amount = _unsigned_integer(value.get("amount"))
            if direction and amount is not None:
                transfers.append(RecentTransfer(timestamp, direction, amount, "TRX", _tx_id(row.get("txID"))))
    return transfers


def _usdt_balance(balances: dict[str, Any], contract: str) -> int:
    for token in _objects(balances.get("trc20")):
        for address, amount in token.items():
            if _canonical_address(address) == contract:
                return _unsigned_integer(amount) or 0
    return 0


def _frozen_trx(account: dict[str, Any]) -> int:
    stake_v2 = sum(_unsigned_integer(item.get("amount")) or 0 for item in _objects(account.get("frozenV2")))
    stake_v1_bandwidth = sum(
        _unsigned_integer(item.get("frozen_balance")) or 0 for item in _objects(account.get("frozen"))
    )
    stake_v1_energy = _object(_object(account.get("account_resource")).get("frozen_balance_for_energy"))
    return stake_v2 + stake_v1_bandwidth + (_unsigned_integer(stake_v1_energy.get("frozen_balance")) or 0)


def telegram_text_length(text: str) -> int:
    """Telegram 实体的起点与长度均按 UTF-16 代码单元计算。"""
    return len(text.encode("utf-16-le")) // 2


def _permission_section(title: str, permission: dict[str, Any], budget: int) -> str:
    if not permission:
        return f"{title}：无"
    name = " ".join(permission["permission_name"].split())[:48].encode("utf-8", errors="replace").decode()
    threshold = _unsigned_integer(permission["threshold"]) or 0
    title = f"{title} · {name}" if name else title
    lines = [f"{title}（阈值 {threshold}）"]
    keys = permission["keys"]
    used = telegram_text_length(lines[0])
    omitted_budget = telegram_text_length(f"\n另有 {len(keys)} 个密钥未显示")
    for index, key in enumerate(keys):
        address = _canonical_address(key["address"]) or "未知地址"
        weight = _unsigned_integer(key["weight"]) or 0
        line = f"{address}（权重 {weight}）"
        line_size = telegram_text_length(line) + 1
        remaining_budget = omitted_budget if index + 1 < len(keys) else 0
        if used + line_size + remaining_budget > budget:
            lines.append(f"另有 {len(keys) - index} 个密钥未显示")
            break
        lines.append(line)
        used += line_size
    return "\n".join(lines)


def _address_links(address: str) -> list[dict[str, str]]:
    return [
        {"text": "链上账户详情", "url": f"{TRONSCAN_URL}/address/{address}"},
        {"text": "更多转账记录", "url": f"{TRONSCAN_URL}/address/{address}/transfers"},
    ]


def _format_reply(address: str, contract: str, details: TronAddressDetails) -> AddressLookupReply:
    account = details.account
    normalized_resources = normalize_tron_resource_state(details.resources)
    resources = {
        name: _unsigned_integer(normalized_resources[name]) or 0 for name in (
            "energy_used", "energy_limit", "energy_available", "net_used", "net_limit", "free_net_used", "free_net_limit",
        )
    }
    trx_balance = _unsigned_integer(account.get("balance"))
    if trx_balance is None:
        trx_balance = _unsigned_integer(details.balances.get("balance")) or 0
    account_type = str(account.get("type", account.get("account_type", "Normal"))).casefold()
    last_active_at = account.get("latest_opration_time") or account.get("latest_operation_time")
    overview = "\n".join([
        "TRON 地址查询",
        f"地址：{address}",
        f"账户类型：{ACCOUNT_TYPES.get(account_type, '未知')}",
        f"创建时间：{_local_time(_timestamp(account.get('create_time')))}",
        f"最后活跃：{_local_time(_timestamp(last_active_at))}",
        f"TRX 余额：{_amount(trx_balance)} TRX",
        f"TRX 质押：{_amount(_frozen_trx(account))} TRX",
        f"USDT 余额：{_amount(_usdt_balance(details.balances, contract))} USDT",
        f"能量：{resources['energy_used']} / {resources['energy_limit']}（可用 {resources['energy_available']}）",
        f"质押带宽：{resources['net_used']} / {resources['net_limit']}",
        f"免费带宽：{resources['free_net_used']} / {resources['free_net_limit']}",
    ])

    usdt = _usdt_transfers(address, contract, details.token_transfers)
    incoming = sum(item.direction == "转入" for item in usdt)
    outgoing = sum(item.direction == "转出" for item in usdt)
    self_transfers = sum(item.direction == "自转账" for item in usdt)
    recent = sorted(
        [*usdt, *_trx_transfers(address, details.native_transactions)], key=lambda item: item.timestamp, reverse=True,
    )[:5]
    history = [
        "近期确认转账",
        f"本次查得 USDT 转入 {incoming} 笔，转出 {outgoing} 笔，自转账 {self_transfers} 笔",
    ]
    keyboard = [_address_links(address)]
    transaction_links = []
    for index, item in enumerate(recent, start=1):
        history.append(f"{index}. {_local_time(item.timestamp)} {item.direction} {_amount(item.amount)} {item.currency}")
        if item.tx_id:
            transaction_links.append({"text": f"交易 {index}", "url": f"{TRONSCAN_URL}/transaction/{item.tx_id}"})
    if not recent:
        history.append("未查到确认转账。")
    keyboard.extend(transaction_links[index:index + 3] for index in range(0, len(transaction_links), 3))

    history_text = "\n".join(history)
    permissions = normalize_account_permission_state(account)
    active_permissions = permissions.get("active_permissions") or []
    budget = (TELEGRAM_TEXT_LIMIT - telegram_text_length(overview) - telegram_text_length(history_text) - 6) // 2
    owner_text = _permission_section("拥有者权限 (Owner)", permissions.get("owner_permission") or {}, budget)
    active_text = _permission_section("活跃权限 (Active)", active_permissions[0] if active_permissions else {}, budget)
    return {
        "text": "\n\n".join([overview, owner_text, active_text, history_text]),
        "reply_markup": {"inline_keyboard": keyboard},
    }


def build_address_lookup_reply(address: str) -> AddressLookupReply:
    """查询公开链上数据，渲染一条回复，网络错误由发送任务处理。"""
    address = address.strip()
    if not is_valid_tron_address(address):
        return {"text": "请输入有效的 TRON 地址。", "reply_markup": None}
    try:
        provider, _ = configure_tron_provider()
    except TronConfigurationError:
        return {"text": "TRON 实时查询暂不可用。", "reply_markup": None}

    contract = _canonical_address(provider.usdt_contract)
    if not contract:
        return {"text": "TRON 实时查询暂不可用。", "reply_markup": None}
    details = provider.get_address_details(address)
    if details is None:
        return {
            "text": f"此 TRON 地址尚未激活：{address}",
            "reply_markup": {"inline_keyboard": [_address_links(address)]},
        }
    try:
        return _format_reply(address, contract, details)
    except OverflowError:
        raise ValueError("Invalid TRON address lookup numeric value") from None
