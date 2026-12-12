"""使用同一套 Telegram 排版发送转账、资源采样和链上告警。"""

from datetime import datetime
from typing import Any

from django.utils import timezone

from botcore.bot.tron_permission_summary import permission_summary
from botcore.commerce.services import format_sun
from botcore.models import TronAddress, TronAlert, TronNotification, TronSubscription
from botcore.tron.address_lookup import TRONSCAN_URL, telegram_text_length
from botcore.tron.addresses import is_valid_tron_address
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
_DIRECTIONS = {"收入": ("🟢", "+"), "支出": ("🔴", "-"), "自转账": ("🔄", "")}


class _Notice:
    """分段记录 UTF-16 偏移，备注和链上数据始终按纯文本处理。"""

    def __init__(self, title: str, subscription: TronSubscription) -> None:
        self.address = subscription.address
        self.parts: list[str] = []
        self.entities: list[_Record] = []
        self.options: dict[str, Any] = {"entities": self.entities}
        self.offset = 0
        self.append(title, "bold")
        self.append("\n")
        self.field("地址备注", " ".join(subscription.remark.split()) or "未设置")
        self.append("\n")

    def append(self, text: str, style: str = "") -> None:
        length = telegram_text_length(text)
        if style:
            self.entities.append({"type": style, "offset": self.offset, "length": length})
        self.parts.append(text)
        self.offset += length

    def field(self, label: str, value: str, style: str = "") -> None:
        self.append("\n")
        self.append(f"{label}：", "bold")
        self.append(value, style)

    def balances(self) -> None:
        address = self.address
        if address.status == TronAddress.Status.OK and address.last_checked_at is not None:
            self.field("USDT余额", f"{format_sun(address.usdt_balance_sun)} USDT")
            self.field("TRX余额", f"{format_sun(address.balance_sun)} TRX")
            self.field("余额快照", f"{timezone.localtime(address.last_checked_at):%Y-%m-%d %H:%M:%S}")
        else:
            self.field("USDT余额", "暂无快照")
            self.field("TRX余额", "暂无快照")

    def details(self, tx_id: str | None = None) -> None:
        if tx_id is None:
            label, path = "查看地址详情", f"address/{self.address.address}"
        elif normalized := normalized_tx_id(tx_id):
            label, path = "查看交易详情", f"transaction/{normalized}"
        else:
            self.field("交易哈希", tx_id, "code")
            return
        self.options["reply_markup"] = {"inline_keyboard": [[{
            "text": f"🔍 {label}", "url": f"{TRONSCAN_URL}/{path}",
        }]]}

    def render(self) -> _Message:
        return "".join(self.parts), self.options


def notification_message(record: _Record, subscription: TronSubscription, source: _Record | None) -> _Message:
    """旧队列或来源不匹配时保留原正文，不根据当前阈值重算历史提醒。"""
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
    icon, sign = _DIRECTIONS[direction]
    currency = event["currency"]
    amount = f"{sign}{format_sun(event['amount_sun'])} {currency}"
    message = _Notice(f"{icon} {direction} {currency} 提醒    {amount}", subscription)
    message.field("付款地址", event["from_address"], "code")
    message.field("收款地址", event["to_address"], "code")
    local_time = timezone.localtime(datetime.fromisoformat(record["observed_at"]))
    message.field("交易时间", f"{local_time:%Y-%m-%d %H:%M:%S}")
    message.field("交易金额", amount, "bold")
    message.balances()
    if normalized_tx_id(event["tx_id"]):
        message.field("转账消耗", "见交易详情")
    message.details(event["tx_id"])

    message.append("\n")
    day = "今日" if local_time.date() == timezone.localdate() else "当日"
    totals = record["daily_totals"]
    income, expense = totals["income_sun"], totals["expense_sun"]
    message.field(f"{day}收入", f"{format_sun(income)} {currency}")
    message.field(f"{day}支出", f"{format_sun(expense)} {currency}")
    message.field(f"{day}净额", f"{format_sun(income - expense)} {currency}", "bold")
    message.append("\n仅统计已监听的转账，不含手续费")
    return message.render()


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
        icon, action = ("🟢", "增加") if after > before else ("🔴", "减少")
        title = f"{icon} {RESOURCE_METRICS[field][0]}{action}提醒    {after - before:+d}"
    else:
        title = "🔄 资源变动提醒    能量与带宽"
    message = _Notice(title, subscription)
    message.field("监听地址", subscription.address.address, "code")
    message.field("上次采样", f"{timezone.localtime(previous):%Y-%m-%d %H:%M:%S}")
    message.field("本次采样", f"{timezone.localtime(observed):%Y-%m-%d %H:%M:%S}")
    for field in fields:
        before, after = changes[field]
        message.field(f"可用{RESOURCE_METRICS[field][0]}", f"{before} → {after}（{after - before:+d}）", "bold")
    message.append("\n")
    message.balances()
    message.details()
    return message.render()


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
        message = _Notice("🔐 账户权限变动提醒", subscription)
        message.field("监听地址", address, "code")
        if rows[0][0] not in ("上次权限", "权限对比"):
            message.field("对比基准", "已保存的权限快照")
        for label, value in rows:
            signer, bracket, weight = value.partition("（")
            if bracket and is_valid_tron_address(signer):
                message.field(label, signer, "code")
                message.append(bracket + weight)
            else:
                message.field(label, value)
    elif kind == TronAlert.Type.AUTHORIZATION_CHANGED:
        title = authorization_title(state, address)
        if title is None:
            return None
        amount = int(state["amount_raw"])
        icon = "✅" if amount == 0 else "⚠️"
        message = _Notice(f"{icon} {title}", subscription)
        message.field("监听地址", address, "code")
        message.field("合约地址", state["contract_address"], "code")
        message.field("被授权地址", state["spender_address"], "code")
        # 仅主网 USDT 有已知精度，其他合约不能套用六位小数。
        if state["contract_address"] == DEFAULT_USDT_CONTRACT:
            message.field("授权额度", f"{format_sun(amount)} USDT", "bold")
        else:
            message.field("授权额度（原始单位）", str(amount), "bold")
    elif kind == TronAlert.Type.TRC10_TRANSFER:
        direction = trc10_direction(state, address)
        if direction is None:
            return None
        icon, sign = _DIRECTIONS[direction]
        message = _Notice(f"{icon} TRC10 {direction}提醒", subscription)
        message.field("付款地址", state["from_address"], "code")
        message.field("收款地址", state["to_address"], "code")
        message.field("代币 ID", state["token_id"], "code")
        message.field("转账数量（原始单位）", f"{sign}{state['amount_raw']}", "bold")
    else:
        return None
    observed = timezone.localtime(datetime.fromisoformat(record["observed_at"]))
    message.field("交易时间", f"{observed:%Y-%m-%d %H:%M:%S}")
    message.append("\n")
    message.balances()
    message.details(alert["tx_id"])
    return message.render()
