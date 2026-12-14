"""生成只读 TRON 地址查询的 Telegram 回复。"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, NotRequired, TypedDict

from django.utils import timezone

from botcore.tron.addresses import hex_to_address, is_valid_tron_address
from botcore.tron.normalization import normalize_account_permission_state, normalize_tron_resource_state, snapshot_integer
from botcore.tron.providers import (
    NATIVE_HISTORY_LIMIT,
    TronAddressDetails,
    TronConfigurationError,
    configure_tron_provider,
)
from botcore.tron.telegram_message import TELEGRAM_TEXT_LIMIT, TRONSCAN_URL, TronMessage, telegram_text_length
from botcore.tron.transaction_indexes import normalized_tx_id

TRON_RAW_AMOUNT_LIMIT = (1 << 256) - 1
ACCOUNT_TYPES = {
    "normal": "普通账户", "0": "普通账户",
    "assetissue": "资产发行账户", "1": "资产发行账户",
    "contract": "合约账户", "2": "合约账户",
}


class AddressLookupReply(TypedDict):
    text: str
    reply_markup: dict[str, Any] | None
    entities: NotRequired[list[dict[str, Any]]]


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
    return timezone.localtime(value).strftime("%Y-%m-%d %H:%M:%S") if value else "—"


def _amount(value: int, *, minimum_places: int = 2) -> str:
    whole, fraction = divmod(value, 1_000_000)
    decimals = f"{fraction:06d}".rstrip("0").ljust(minimum_places, "0")
    return f"{whole:,}.{decimals}" if decimals else f"{whole:,}"


def _tx_id(value: Any) -> str:
    return normalized_tx_id(value) or ""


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
        if timestamp is None or not results or any(result.get("contractRet") != "SUCCESS" for result in results):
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


def _usdt_balance(balances: dict[str, Any], contract: str) -> int | None:
    if not balances:
        return None
    tokens = balances.get("trc20", [])
    if not isinstance(tokens, list):
        raise ValueError("无效的 TRON 代币余额列表。")
    value = None
    for token in tokens:
        if not isinstance(token, dict) or not token:
            raise ValueError("无效的 TRON 代币余额记录。")
        for address, amount in token.items():
            if _canonical_address(address) != contract:
                continue
            if value is not None:
                raise ValueError("重复的 USDT 余额。")
            value = _unsigned_integer(amount)
            if value is None:
                raise ValueError("无效的 USDT 余额。")
    return value or 0


def _stake_total(rows: Any, field: str) -> int:
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("无效的 TRON 质押明细。")
    return sum(snapshot_integer(row.get(field, 0)) for row in rows)


def _frozen_trx(account: dict[str, Any]) -> int:
    stake_v2 = _stake_total(account.get("frozenV2", []), "amount")
    stake_v1_bandwidth = _stake_total(account.get("frozen", []), "frozen_balance")
    resources = account.get("account_resource", {})
    if not isinstance(resources, dict):
        raise ValueError("无效的 TRON 账户资源。")
    stake_v1_energy = resources.get("frozen_balance_for_energy", {})
    if not isinstance(stake_v1_energy, dict):
        raise ValueError("无效的 TRON 能量质押明细。")
    # 自有质押包含已经委托给别人的份额，排除收到的委托和解锁中的份额。
    delegated = sum(
        snapshot_integer(account.get(f"delegated_{field}_balance_for_bandwidth", 0))
        + snapshot_integer(resources.get(f"delegated_{field}_balance_for_energy", 0))
        for field in ("frozen", "frozenV2")
    )
    return stake_v2 + stake_v1_bandwidth + snapshot_integer(stake_v1_energy.get("frozen_balance", 0)) + delegated


def _account_type(account: dict[str, Any], permissions: dict[str, Any]) -> str:
    kind = str(account.get("type", account.get("account_type", "Normal"))).casefold()
    label = ACCOUNT_TYPES.get(kind, "未知")
    if label != "普通账户":
        return label
    # 默认 Owner 和 Active 常为同一签名人。多组 Active 也可能各自只需一个签名。
    active = permissions.get("active_permissions", [])
    roles = [permissions.get("owner_permission", {}), *active]
    signers = {
        address for role in roles for key in role.get("keys", [])
        if (address := _canonical_address(key["address"]))
    }
    if len(active) > 1 or len(signers) > 1 or any(role.get("threshold", 0) > 1 for role in roles):
        return "多签账户"
    return label


def _heading(address: str, description: str) -> TronMessage:
    message = TronMessage()
    message.paragraph("🔔账户查询 → [ TRON ]")
    message.paragraph(f"👤{description}")
    message.address("查询地址", address)
    return message


def _overview(address: str, contract: str, details: TronAddressDetails, permissions: dict[str, Any]) -> TronMessage:
    account = details.account
    last_active = account.get("latest_opration_time") or account.get("latest_operation_time")
    trx = snapshot_integer(account.get("balance", details.balances.get("balance", 0)))
    usdt = _usdt_balance(details.balances, contract)
    message = _heading(address, f"账户类型：{_account_type(account, permissions)}")
    message.paragraph(f"⏰创建时间：{_local_time(_timestamp(account.get('create_time')))}")
    message.paragraph(f"⭐最后活跃：{_local_time(_timestamp(last_active))}")
    message.paragraph("💰资产与资源", "bold")
    message.paragraph(f"💵TRX 余额：{_amount(trx)} TRX")
    message.paragraph(f"💵TRX 质押：{_amount(_frozen_trx(account), minimum_places=0)} TRX")
    message.paragraph(f"💵USDT 余额：{_amount(usdt)} USDT" if usdt is not None else "💵USDT 余额：—")
    resources = normalize_tron_resource_state(details.resources, strict=True)
    for label, key in (("⚡可用能量", "energy"), ("🌐质押带宽", "net"), ("🌐免费带宽", "free_net")):
        limit = resources[f"{key}_limit"]
        used = resources[f"{key}_used"]
        message.paragraph(f"{label}：{max(limit - used, 0):,} / {limit:,}")
    return message


def _permission_section(title: str, permission: dict[str, Any], budget: int) -> TronMessage:
    message = TronMessage()
    if title:
        message.paragraph(title, "bold")
    if not permission:
        message.append("：无")
        return message
    # 不能让链上名称中的换行或控制字符形成新的字段。
    name = " ".join(permission["permission_name"].split())[:48]
    name = "".join(char for char in name if char.isprintable()) or "—"
    threshold = _unsigned_integer(permission["threshold"]) or "—"
    message.paragraph(f"权限名称：{name}（阈值 {threshold}）")
    keys = permission["keys"]
    if not keys:
        message.paragraph("签名地址：未提供")
    for index, key in enumerate(keys):
        address = _canonical_address(key["address"])
        weight = _unsigned_integer(key["weight"]) or "—"
        row = TronMessage()
        if address:
            row.address(f"签名地址（权重 {weight}）", address)
        else:
            row.paragraph(f"未知地址（权重 {weight}）")
        remaining = len(keys) - index
        reserve = telegram_text_length(f"\n\n另有 {remaining} 个密钥未显示") if remaining > 1 else 0
        if message.offset + 2 + row.offset + reserve > budget:
            message.paragraph(f"另有 {remaining} 个密钥未显示")
            break
        message.section(row)
    return message


def _append_permissions(message: TronMessage, permissions: dict[str, Any], history: TronMessage) -> None:
    message.paragraph("🔐账户权限", "bold")
    roles = [("拥有者（Owner）权限", permissions.get("owner_permission") or {})]
    if witness := permissions.get("witness_permission"):
        roles.append(("见证人（Witness）权限", witness))
    active = permissions.get("active_permissions") or [{}]
    roles.extend(("活跃（Active）权限" if index == 0 else "", role) for index, role in enumerate(active))
    # 给后续权限组、最近交易与链接保留空间。整条消息仅在组或签名人边界截断。
    budget = TELEGRAM_TEXT_LIMIT - history.offset - 2
    for index, (title, role) in enumerate(roles):
        remaining = len(roles) - index
        omitted = f"另有 {remaining} 组权限已省略，请查看链上详情。"
        reserve = telegram_text_length(omitted) + 2 if remaining > 1 else 0
        available = budget - message.offset - 2 - reserve
        section = _permission_section(title, role, max(240, available // remaining))
        if section.offset > available or len(message.entities) + len(section.entities) + len(history.entities) > 100:
            message.paragraph(omitted)
            break
        message.section(section)


def _history(address: str, contract: str, details: TronAddressDetails) -> TronMessage:
    usdt = _usdt_transfers(address, contract, details.token_transfers)
    incoming = sum(item.direction == "转入" for item in usdt)
    outgoing = sum(item.direction == "转出" for item in usdt)
    self_transfers = sum(item.direction == "自转账" for item in usdt)
    trx = _trx_transfers(address, details.native_transactions)
    recent = sorted([*usdt, *trx], key=lambda item: item.timestamp, reverse=True)[:5]
    message = TronMessage()
    message.paragraph("🧾最近交易（本次查询）", "bold")
    message.paragraph(f"📤USDT 支出笔数：{outgoing}")
    message.paragraph(f"📥USDT 收入笔数：{incoming}")
    if self_transfers:
        message.paragraph(f"🔄USDT 自转笔数：{self_transfers}")
    for item in recent:
        message.paragraph(f"{_local_time(item.timestamp)} {item.direction} ")
        amount = f"{_amount(item.amount)} {item.currency}"
        if item.tx_id:
            message.append(amount, "text_link", url=f"{TRONSCAN_URL}/transaction/{item.tx_id}")
        else:
            message.append(amount)
    if not recent:
        message.paragraph("未查到确认转账。")
    if len(details.native_transactions) >= NATIVE_HISTORY_LIMIT and len(trx) < 5:
        message.paragraph(f"TRX 仅查最近 {NATIVE_HISTORY_LIMIT} 条链上操作，更多请点「查询转账记录」。")
    return message


def _address_links(address: str) -> list[dict[str, str]]:
    return [
        {"text": "🔎链上查询详情", "url": f"{TRONSCAN_URL}/address/{address}"},
        {"text": "🔎查询转账记录", "url": f"{TRONSCAN_URL}/address/{address}/transfers"},
    ]


def _format_reply(address: str, contract: str, details: TronAddressDetails | None) -> AddressLookupReply:
    if details is None:
        message = _heading(address, "账户状态：尚未激活")
    else:
        permissions = normalize_account_permission_state(details.account)
        message = _overview(address, contract, details, permissions)
        history = _history(address, contract, details)
        _append_permissions(message, permissions, history)
        message.section(history)
    return {
        "text": "".join(message.parts),
        "entities": message.entities,
        "reply_markup": {"inline_keyboard": [_address_links(address)]},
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
    try:
        return _format_reply(address, contract, details)
    except (ValueError, OverflowError):
        raise ValueError("Invalid TRON address lookup numeric value") from None
