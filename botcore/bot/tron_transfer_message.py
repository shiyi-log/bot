"""把转账事件和投递时的私有订阅信息排成 Telegram 消息。"""

from datetime import datetime
from typing import Any

from django.utils import timezone

from botcore.commerce.services import format_sun
from botcore.models import TronAddress, TronSubscription
from botcore.tron.address_lookup import TRONSCAN_URL, telegram_text_length
from botcore.tron.addresses import is_valid_tron_address
from botcore.tron.notification_events import transfer_direction, valid_daily_totals
from botcore.tron.transaction_indexes import normalized_tx_id


def notification_message(
    record: dict[str, Any], subscription: TronSubscription, event: dict[str, Any] | None,
) -> tuple[str, dict[str, Any]]:
    """旧通知、资源提醒和来源不匹配的记录沿用入队正文，避免误报其他地址的转账。"""
    if event is not None and (
        type(event.get("id")) is int and event["id"] == record["source_id"]
        and event.get("block_timestamp") == record["observed_at"]
        and event.get("currency") in ("TRX", "USDT")
        and type(event.get("amount_sun")) is int and event["amount_sun"] > 0
        and isinstance(event.get("tx_id"), str) and 1 <= len(event["tx_id"]) <= 128 and event["tx_id"].isprintable()
        and all(
            isinstance(event.get(key), str) and is_valid_tron_address(event[key])
            for key in ("from_address", "to_address")
        )
        and subscription.address.address in (event["from_address"], event["to_address"])
        and valid_daily_totals(record.get("daily_totals"))
    ):
        return _format_transfer(
            event, record["daily_totals"], subscription, datetime.fromisoformat(record["observed_at"]),
        )
    text = record["text"]
    if subscription.remark:
        text = f"{text}\n地址备注：{subscription.remark}"
    return text, {}


def _format_transfer(
    event: dict[str, Any], totals: dict[str, int], subscription: TronSubscription, observed_at: datetime,
) -> tuple[str, dict[str, Any]]:
    """返回纯文本与 Telegram 实体，用户备注不参与任何标记语法解析。"""
    address = subscription.address
    direction = transfer_direction(address.address, event["from_address"], event["to_address"])
    icon, sign = {"收入": ("🟢", "+"), "支出": ("🔴", "-"), "自转账": ("🔄", "")}[direction]
    currency = event["currency"]
    amount = f"{sign}{format_sun(event['amount_sun'])} {currency}"
    title = f"{icon} {direction} {currency} 提醒    {amount}"
    parts = []
    entities = []
    options: dict[str, Any] = {"entities": entities}
    offset = 0

    def append(text: str, style: str = "") -> None:
        nonlocal offset
        length = telegram_text_length(text)
        if style:
            entities.append({"type": style, "offset": offset, "length": length})
        parts.append(text)
        offset += length

    def field(label: str, value: str, style: str = "") -> None:
        append("\n")
        append(f"{label}：", "bold")
        append(value, style)

    append(title, "bold")
    append("\n")
    remark = " ".join(subscription.remark.split())
    field("地址备注", remark or "未设置")
    append("\n")
    field("付款地址", event["from_address"], "code")
    field("收款地址", event["to_address"], "code")
    local_time = timezone.localtime(observed_at)
    field("交易时间", f"{local_time:%Y-%m-%d %H:%M:%S}")
    field("交易金额", amount, "bold")

    if address.status == TronAddress.Status.OK and address.last_checked_at is not None:
        field("USDT余额", f"{format_sun(address.usdt_balance_sun)} USDT")
        field("TRX余额", f"{format_sun(address.balance_sun)} TRX")
        field("余额快照", f"{timezone.localtime(address.last_checked_at):%Y-%m-%d %H:%M:%S}")
    else:
        field("USDT余额", "暂无快照")
        field("TRX余额", "暂无快照")

    tx_id = normalized_tx_id(event["tx_id"])
    if tx_id:
        field("转账消耗", "见交易详情")
        options["reply_markup"] = {"inline_keyboard": [[{
            "text": "🔍 查看交易详情", "url": f"{TRONSCAN_URL}/transaction/{tx_id}",
        }]]}
    else:
        field("交易哈希", event["tx_id"], "code")

    append("\n")
    day = "今日" if local_time.date() == timezone.localdate() else "当日"
    income, expense = totals["income_sun"], totals["expense_sun"]
    field(f"{day}收入", f"{format_sun(income)} {currency}")
    field(f"{day}支出", f"{format_sun(expense)} {currency}")
    field(f"{day}净额", f"{format_sun(income - expense)} {currency}", "bold")
    append("\n仅统计已监听的转账，不含手续费")
    return "".join(parts), options
