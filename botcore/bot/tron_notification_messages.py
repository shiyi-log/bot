"""使用同一套 Telegram 排版发送转账、资源采样和链上告警。"""

from datetime import datetime
from typing import Any

from django.utils import timezone

from botcore.bot.tron_permission_summary import permission_summary
from botcore.commerce.services import format_sun
from botcore.models import TronAlert, TronNotification, TronSubscription
from botcore.tron.address_lookup import TELEGRAM_TEXT_LIMIT, TRONSCAN_URL, telegram_text_length
from botcore.tron.addresses import is_valid_tron_address
from botcore.tron.approval_history import approval_key
from botcore.tron.notification_events import (
    RESOURCE_METRICS,
    authorization_title,
    resource_changes,
    transfer_direction,
    trc10_direction,
    valid_daily_totals,
)
from botcore.tron.providers import DEFAULT_USDT_CONTRACT
from botcore.tron.transaction_indexes import normalized_tx_id


_Record = dict[str, Any]
_Message = tuple[str, dict[str, Any]]


def _amount(sun: int, currency: str) -> str:
    # 只补足两位小数，保留最小单位，避免小额转账显示为零。
    units, _, fraction = format_sun(sun).partition(".")
    return f"{units}.{fraction.ljust(2, '0')} {currency}"


class _Notice:
    """分段记录 UTF-16 偏移，确保地址可单独复制。"""

    def __init__(self, title: str) -> None:
        self.parts: list[str] = []
        self.entities: list[_Record] = []
        self.offset = 0
        self.append(f"🔔账户变化 → [ {title} ]")

    def append(self, text: str, style: str = "") -> None:
        length = telegram_text_length(text)
        if style:
            self.entities.append({"type": style, "offset": self.offset, "length": length})
        self.parts.append(text)
        self.offset += length

    def address(self, label: str, value: str, *, blank_line: bool = False) -> None:
        self.append(f"\n\n📪{label}：\n")
        if blank_line:
            self.append("\n")
        self.append(value, "code")

    def transfer_addresses(self, sender: str, recipient: str) -> None:
        self.address("转账地址", sender)
        self.address("收款地址", recipient)

    def transaction(self, observed_at: str, tx_id: str, *, label: str = "交易时间") -> _Message:
        local_time = timezone.localtime(datetime.fromisoformat(observed_at))
        self.append(f"\n\n⏰{label}：{local_time:%Y-%m-%d %H:%M:%S}")
        if normalized := normalized_tx_id(tx_id):
            return self.with_button("查询交易详情", f"transaction/{normalized}")
        self.append("\n\n交易哈希：")
        self.append(tx_id, "code")
        return "".join(self.parts), {"entities": self.entities}

    def with_button(self, label: str, path: str) -> _Message:
        button = {"text": label, "url": f"{TRONSCAN_URL}/{path}"}
        return "".join(self.parts), {"entities": self.entities, "reply_markup": {"inline_keyboard": [[button]]}}


def notification_message(record: _Record, subscription: TronSubscription, source: _Record | None) -> _Message:
    """旧队列或来源不匹配时保留原正文，不根据当前阈值重算历史提醒。"""
    if source and source.get("parts"):
        if tx_id := normalized_tx_id(record.get("group_tx_id")):
            return _grouped_message(tx_id, record["observed_at"], subscription, source["parts"])
        # 分组标识损坏时无法确认各段属于同笔交易，只回退至第一条仍在监听的原文。
        return _one_message(source["parts"][0][0], subscription, None)
    return _one_message(record, subscription, source)


def _one_message(record: _Record, subscription: TronSubscription, source: _Record | None) -> _Message:
    if source is not None and type(source.get("id")) is int and source["id"] == record["source_id"]:
        if record["kind"] == TronNotification.Kind.TRANSFER:
            message = _transfer(record, subscription, source)
        else:
            message = _alert(record, subscription, source)
        if message is not None:
            return message
    text = record["text"]
    if subscription.remark:
        text = f"{text}\n地址备注：{subscription.remark}"
    return text, {}


def _grouped_message(
    tx_id: str, observed_at: str, subscription: TronSubscription, parts: list[tuple[_Record, _Record | None]],
) -> _Message:
    """同一交易的不同去向和合约变动分段显示，只发一个详情按钮。"""
    message = _Notice("交易变动")
    shown = 0
    remark = subscription.remark
    for part, source in parts:
        if not source or normalized_tx_id(source.get("tx_id")) != tx_id:
            source = None
        text, options = _one_message(part, subscription, source)
        if len(parts) == 1:
            return text, options
        # 每段保留自身标题，时间与按钮共用。按完整段落截断，不能切开可复制地址。
        content, separator, _ = text.rpartition("\n\n⏰")
        prefix = "🔔账户变化 → "
        if separator and "reply_markup" in options:
            section = "\n\n" + content.removeprefix(prefix)
            entities = options["entities"]
        else:
            # 仅用仍在监听的当前段落原文回退，避免带回已暂停的主段落或另一笔交易的数据。
            section = "\n\n" + part["text"].partition("\n区块时间：")[0]
            if remark:
                section += f"\n地址备注：{remark}"
                remark = ""
            entities = []
        if message.offset + telegram_text_length(section) > TELEGRAM_TEXT_LIMIT - 100 or len(message.entities) + len(entities) > 100:
            break
        shift = message.offset + 2 - telegram_text_length(prefix)
        message.append(section)
        message.entities.extend({**entity, "offset": entity["offset"] + shift} for entity in entities)
        shown += 1
    if shown < len(parts):
        message.append(f"\n\n另有 {len(parts) - shown} 项变动，请查看交易详情。")
    return message.transaction(observed_at, tx_id, label="变化时间")


def _matches_transaction(record: _Record, source: _Record) -> bool:
    tx_id = source.get("tx_id")
    return (
        source.get("block_timestamp") == record["observed_at"]
        and isinstance(tx_id, str) and 1 <= len(tx_id) <= 128 and tx_id.isprintable()
    )


def _transfer(record: _Record, subscription: TronSubscription, event: _Record) -> _Message | None:
    address = subscription.address.address
    if not (
        _matches_transaction(record, event)
        and event.get("currency") in ("TRX", "USDT")
        and type(event.get("amount_sun")) is int and event["amount_sun"] > 0
        and all(
            isinstance(event.get(key), str) and is_valid_tron_address(event[key])
            for key in ("from_address", "to_address")
        )
        and address in (event["from_address"], event["to_address"])
        and valid_daily_totals(record.get("daily_totals"))
    ):
        return None
    direction = transfer_direction(address, event["from_address"], event["to_address"])
    if "asset_events" in event:
        combined = _asset_message(record, subscription, event, direction)
        if combined is not None:
            return combined
    return _single_transfer(event, direction, event["amount_sun"])


def _single_transfer(event: _Record, direction: str, amount: int) -> _Message:
    currency = event["currency"]
    message = _Notice(f"{currency} {direction}")
    message.transfer_addresses(event["from_address"], event["to_address"])
    message.append(f"\n\n💵交易金额：{_amount(amount, currency)}")
    return message.transaction(event["block_timestamp"], event["tx_id"])


def _asset_message(record: _Record, subscription: TronSubscription, event: _Record, direction: str) -> _Message | None:
    tx_id = normalized_tx_id(event["tx_id"])
    if not tx_id or direction == "自转账":
        return None
    amounts = {event["currency"]: event["amount_sun"]}
    for pk, other in zip(record["asset_event_ids"][1:], event["asset_events"], strict=True):
        if not (
            isinstance(other, dict) and other.get("id") == pk
            and normalized_tx_id(other.get("tx_id")) == tx_id
            and all(other.get(k) == event.get(k) for k in (
                "block_number", "block_timestamp", "from_address", "to_address",
            ))
            and other.get("currency") in ("TRX", "USDT")
            and type(other.get("amount_sun")) is int and other["amount_sun"] > 0
        ):
            return None
        currency = other["currency"]
        amounts[currency] = amounts.get(currency, 0) + other["amount_sun"]
    available = record.get("asset_available")
    usage = record.get("asset_usage")
    if not isinstance(available, dict) or not isinstance(usage, dict):
        return None
    # 等待投递期间暂停或重新启用资源监听时，只保留仍然生效的转账。
    if (
        direction != "支出" or not subscription.resource_started_at
        or subscription.resource_started_at >= datetime.fromisoformat(record["observed_at"])
    ):
        usage = {}
    resources = {
        k: usage[k] for k in RESOURCE_METRICS if type(usage.get(k)) is int and 0 < usage[k] < 1 << 63
    }
    if len(amounts) + len(resources) < 2:
        return _single_transfer(event, direction, amounts[event["currency"]])
    message = _Notice(f"资产{direction}")
    message.transfer_addresses(event["from_address"], event["to_address"])
    sign = "-" if direction == "支出" else "+"
    for currency in ("TRX", "USDT"):
        if currency not in amounts:
            continue
        message.append(f"\n\n💵交易 {currency}：{sign}{_asset_amount(amounts[currency], currency)}")
        balance = available.get(currency)
        if type(balance) is int and balance >= 0:
            message.append(f"\n\n💵可用 {currency}：{_asset_amount(balance, currency)}")
    for field, consumed in resources.items():
        _resource_lines(message, field, -consumed, available.get(field))
    return message.transaction(record["observed_at"], tx_id, label="变化时间")


def _asset_amount(sun: int, currency: str) -> str:
    return f"{format_sun(sun)} TRX" if currency == "TRX" else _amount(sun, currency)


def _resource_lines(message: _Notice, field: str, delta: int, available: int | None) -> None:
    metric = RESOURCE_METRICS[field][0]
    icon = "⚡" if field == "energy_available" else "🌐"
    message.append(f"\n\n{icon}变动{metric}：{delta:+d}")
    if type(available) is int and available >= 0:
        message.append(f"\n\n{icon}可用{metric}：{available}")


def _sample(record: _Record, subscription: TronSubscription, alert: _Record) -> _Message | None:
    changes = resource_changes(alert.get("previous_value"), alert.get("current_value"))
    fields = record.get("resource_fields")
    if (
        alert.get("sampled_at") != record["observed_at"] or not isinstance(fields, list)
        or not fields or len(fields) > len(changes) or fields != [field for field in changes if field in fields]
    ):
        return None
    try:
        previous = datetime.fromisoformat(alert["previous_sampled_at"])
    except (KeyError, TypeError, ValueError):
        return None
    observed = datetime.fromisoformat(record["observed_at"])
    if timezone.is_naive(previous) or previous >= observed:
        return None

    if len(fields) == 1:
        field = fields[0]
        before, after = changes[field]
        action = "增加" if after > before else "减少"
        title = f"{RESOURCE_METRICS[field][0]} {action}"
    else:
        title = "能量与带宽 变化"
    message = _Notice(title)
    message.address("监听地址", subscription.address.address, blank_line=True)
    for field in fields:
        before, after = changes[field]
        _resource_lines(message, field, after - before, after)
    message.append(f"\n\n⏰变化时间：{timezone.localtime(observed):%Y-%m-%d %H:%M:%S}")
    return message.with_button("查询地址详情", f"address/{subscription.address.address}")


def _approval_amount(state: _Record, previous: object) -> str:
    prefix = ""
    if state["amount_raw"] == "0":
        if (
            not isinstance(previous, dict) or not authorization_title(previous, state["owner_address"])
            or previous["amount_raw"] == "0" or approval_key(previous) != approval_key(state)
        ):
            return "授权额度：原额度未知"
        state = previous
        prefix = "- "
    # 仅主网 USDT 有已知精度，其他合约保留原始整数。
    if state["contract_address"] == DEFAULT_USDT_CONTRACT:
        return f"授权额度：{prefix}{_amount(int(state['amount_raw']), 'USDT')}"
    return f"授权额度（原始单位）：{prefix}{state['amount_raw']}"


def _alert(record: _Record, subscription: TronSubscription, alert: _Record) -> _Message | None:
    address = subscription.address.address
    kind = record.get("alert_type")
    if (
        alert.get("alert_type") != kind or type(alert.get("address")) is not int
        or alert["address"] != subscription.address_id
        or alert.get("address_value") != address or not is_valid_tron_address(address)
    ):
        return None
    if kind == TronAlert.Type.RESOURCE_CHANGED:
        return _sample(record, subscription, alert)
    if not _matches_transaction(record, alert):
        return None

    state = alert.get("current_value")
    if kind == TronAlert.Type.PERMISSION_CHANGED:
        rows = permission_summary(alert.get("previous_value"), state)
        if not rows:
            return None
        message = _Notice("账户权限变动")
        message.address("监听地址", address)
        if rows[0][0] not in ("上次权限", "权限对比"):
            message.append("\n\n📋对比基准：已保存的权限快照")
        for label, value in rows:
            signer, bracket, weight = value.partition("（")
            if bracket and is_valid_tron_address(signer):
                message.address(label, signer)
                message.append(f"\n{bracket}{weight}")
            else:
                message.append(f"\n\n🔐{label}：{value}")
    elif kind == TronAlert.Type.AUTHORIZATION_CHANGED:
        title = authorization_title(state, address)
        if title is None:
            return None
        message = _Notice(title.removesuffix("提醒"))
        revoked = state["amount_raw"] == "0"
        message.address("监听地址", address, blank_line=revoked)
        message.address("合约地址", state["contract_address"], blank_line=revoked)
        message.address("被授权地址", state["spender_address"], blank_line=revoked)
        message.append(f"\n\n💵{_approval_amount(state, alert.get('previous_value'))}")
    elif kind == TronAlert.Type.TRC10_TRANSFER:
        direction = trc10_direction(state, address)
        if direction is None:
            return None
        message = _Notice(f"TRC10 {direction}")
        message.transfer_addresses(state["from_address"], state["to_address"])
        message.append(f"\n\n🪙代币 ID：{state['token_id']}")
        message.append(f"\n\n💵转账数量（原始单位）：{state['amount_raw']}")
    else:
        return None
    return message.transaction(record["observed_at"], alert["tx_id"])
