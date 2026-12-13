"""实时 U 价的查询、付款方式切换与人民币换算。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any

from django.utils import timezone

from botcore.bot.button_copy import render_callback_text
from botcore.bot.transport import is_valid_update_id
from botcore.models import TelegramBotButton
from botcore.services.okx_c2c import PriceBook, PriceDisabled, PriceUnavailable, get_book
from botcore.tron.address_lookup import telegram_text_length

if TYPE_CHECKING:
    from botcore.bot.updates import Reply


PAYMENTS = {"all": "全部", "bank": "银行卡", "aliPay": "支付宝", "wxPay": "微信"}
DIRECTIONS = {"buy": "买入", "sell": "卖出"}
BADGES = {"diamond": "💎", "certified": "✅"}
AMOUNT = r"(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,2})?"
PRICE_CALLBACK = re.compile(rf"up:(0|[1-9][0-9]{{0,18}}):(buy|sell):([a-zA-Z]+):({AMOUNT})")
PRICE_KEYWORD = re.compile(r"(?:实时\s*)?u\s*价(?:\s+(.+))?", re.IGNORECASE)
USAGE = "请输入人民币金额，最多 12 位整数和 2 位小数。\n买入示例 /uprice 1000\n卖出示例 /uprice 卖出 1000"


@dataclass(frozen=True)
class PriceQuery:
    button_id: int = 0
    direction: str = "buy"
    payment: str = "all"
    amount: str = "0"
    message_id: int | None = None


def parse_price_callback(data: str, message: dict[str, Any]) -> PriceQuery | None:
    match = PRICE_CALLBACK.fullmatch(data)
    if not match:
        return None
    source, direction, payment, amount = match.groups()
    button_id = int(source)
    if payment not in PAYMENTS or (button_id and not is_valid_update_id(button_id)):
        return None
    # 仅更新带有该筛选键的原报价消息，避免改写欢迎菜单或其他消息。
    message_id = message.get("message_id")
    markup = message.get("reply_markup")
    rows = markup.get("inline_keyboard") if isinstance(markup, dict) else None
    if not is_valid_update_id(message_id) or not isinstance(rows, list) or not any(
        isinstance(key, dict) and key.get("callback_data") == data
        for row in rows if isinstance(row, list) for key in row
    ):
        return None
    return PriceQuery(button_id, direction, payment, amount, message_id)


def _markup(query: PriceQuery) -> dict:
    def button(direction: str, payment: str, label: str) -> dict[str, str]:
        selected = query.direction == direction and query.payment == payment
        return {
            "text": ("✅" if selected else "") + label,
            "callback_data": f"up:{query.button_id}:{direction}:{payment}:{query.amount}",
        }

    return {"inline_keyboard": [
        [button(query.direction, payment, label) for payment, label in PAYMENTS.items()],
        [button(direction, query.payment, f"{label} USDT") for direction, label in DIRECTIONS.items()],
    ]}


def price_reply(chat_id: int, query: PriceQuery, template: str = "") -> Reply:
    # 回执规划只保留查询条件，先放入菜单以免底部键盘同步覆盖筛选按钮。
    reply: Reply = {
        "chat_id": chat_id, "text": template, "reply_markup": _markup(query),
        "price_request": {"direction": query.direction, "payment": query.payment, "amount": query.amount},
    }
    if query.message_id:
        reply["edit_message_id"] = query.message_id
    return reply


def price_command(chat_id: int, arguments: str) -> Reply:
    parts = arguments.lower().split()
    direction = "buy"
    if parts and parts[0] in ("买入", "卖出", "buy", "sell"):
        direction = "sell" if parts.pop(0) in ("卖出", "sell") else "buy"
    amount = parts[0] if parts else "0"
    if len(parts) > 1 or not re.fullmatch(AMOUNT, amount):
        return {"chat_id": chat_id, "text": USAGE, "reply_markup": None}
    return price_reply(chat_id, PriceQuery(direction=direction, amount=amount))


def price_keyword(chat_id: int, text: str) -> Reply | None:
    match = PRICE_KEYWORD.fullmatch(text)
    return price_command(chat_id, match.group(1) or "") if match else None


def _quote_text(book: PriceBook, payment: str, amount: str) -> tuple[str, list[dict]]:
    offers = [item for item in book.offers if payment == "all" or payment in item.payments][:10]
    stamp = timezone.localtime(book.quoted_at).strftime("%Y-%m-%d %H:%M:%S")
    text = f"❖ 欧易 {PAYMENTS[payment]} {stamp}\n\n"
    if not offers:
        return text + "暂无该付款方式的报价，请切换筛选或稍后重试。", []

    entities = []
    for offer in offers:
        text += BADGES.get(offer.merchant_type, "▫️") + " "
        price = format(offer.price, "f")
        entities.append({"type": "bold", "offset": telegram_text_length(text), "length": len(price)})
        text += f"{price}   {offer.name}\n"

    # 按当前筛选下的首条广告折算，买卖两侧输入均为人民币金额。
    reference = offers[0].price
    units = (Decimal(amount) / reference).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    text += f"\n💵 币数: {amount} / {reference:f} = "
    entities.append({"type": "code", "offset": telegram_text_length(text), "length": len(str(units))})
    return text + f"{units} USDT\n人民币参考价 · 按首条报价换算", entities


def resolve_price_reply(reply: Reply) -> Reply:
    """发送前在数据库事务外取行情，不把内部查询字段传给 Telegram。"""
    request = reply["price_request"]
    rendered = reply.copy()
    del rendered["price_request"]
    try:
        book = get_book(request["direction"])
    except PriceDisabled:
        rendered["text"] = "实时 U 价查询已停用，请联系机器人管理员。"
    except PriceUnavailable:
        rendered["text"] = "欧易场外报价暂时不可用，请稍后点击下方按钮重试。"
    else:
        text, entities = _quote_text(book, request["payment"], request["amount"])
        rendered["text"] = text
        if entities:
            rendered["entities"] = entities
    return render_callback_text(TelegramBotButton.Module.USDT_PRICE, reply["text"], rendered)
