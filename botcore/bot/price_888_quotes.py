"""在更新事务外读取 +888 行情，查询与通知共用金额和 Telegram 实体排版。"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import TYPE_CHECKING

from django.utils import timezone

from botcore.bot.button_copy import render_callback_text
from botcore.models import TelegramBotButton
from botcore.network import network_enabled
from botcore.services.fragment_prices import Listing, Market, MarketUnavailable, get_market, get_rate
from botcore.tron.telegram_message import TronMessage

if TYPE_CHECKING:
    from botcore.bot.updates import Reply
    from botcore.models import Price888Watch


def category(no_four: bool) -> str:
    return "✨ 无4号码" if no_four else "📋 普通号码"


def usd_value(ton: Decimal, rate: Decimal) -> Decimal:
    # 用完整汇率换算，最后才取到美分，监控和用户看到的美元金额保持一致。
    with localcontext() as context:
        context.prec = 60
        return (ton * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _listing(message: TronMessage, listing: Listing, market: Market) -> None:
    message.append(listing.display_number, "bold")
    message.append("\n💎 ")
    amount = format(listing.ton.normalize(), "f")
    if "." not in amount:
        amount += ".0"
    message.append(f"{amount} TON", "bold")
    if market.usd is not None:
        message.append(f"  (~${usd_value(listing.ton, market.usd):,.2f})")
    message.append("\n🔗 ")
    message.append("查看详情", "text_link", url=listing.url)


def _floor(message: TronMessage, market: Market, no_four: bool) -> None:
    items = market.top(no_four)
    if not items:
        message.append(f"{category(no_four)}本页暂无在售号码，请稍后重试。")
        return
    message.append(f"{category(no_four)}地板价 Top {len(items)}", "bold")
    for index, listing in enumerate(items, 1):
        if index > 1:
            message.append("\n──────────────")
        message.append(f"\n{index}. ")
        _listing(message, listing, market)
    if market.usd is None:
        message.append("\n\n美元汇率暂不可用，仅显示 TON。")
    message.append(f"\n\nFragment · {timezone.localtime(market.fetched_at):%H:%M:%S} 北京时间")


def resolve_price_888_reply(reply: Reply) -> Reply:
    """先固定报价再发送，同一回执重试时无需重新取价。"""
    rendered = reply.copy()
    request = rendered.pop("price_888_request")
    if not network_enabled("price_888"):
        rendered["text"] = "888 价格查询和到价提醒已停用，请联系机器人管理员。"
        return rendered
    message = TronMessage()
    try:
        if request == "rate":
            rate, cached = get_rate()
            message.append("💱 TON / USD", "bold")
            message.append(f"\n\n1 TON = ${usd_value(Decimal(1), rate):,.2f}", "bold")
            message.append("\n\n📦 缓存数据" if cached else "\n\n🌐 最新数据")
            message.append(" · Fragment")
        else:
            market, _ = get_market()
            _floor(message, market, request == "no4")
    except MarketUnavailable:
        label = "TON / USD 汇率" if request == "rate" else "+888 地板价"
        rendered["text"] = f"{label}暂时不可用，请稍后重试。"
    else:
        rendered["text"] = "".join(message.parts)
        if message.entities:
            rendered["entities"] = message.entities
        if request == "rate" and reply["text"]:
            return render_callback_text(TelegramBotButton.Module.PRICE_888_RATE, reply["text"], rendered)
    return rendered


def alert_reply(watch: Price888Watch, listing: Listing, market: Market) -> Reply:
    message = TronMessage()
    message.append("🔔 +888 地板价已达标", "bold")
    message.append(f"\n{category(watch.no_four)} · 阈值 ≤ {watch.threshold:,.2f} {watch.currency}\n\n")
    _listing(message, listing, market)
    message.append(f"\n\n{timezone.localtime(market.fetched_at):%Y-%m-%d %H:%M:%S} 北京时间")
    message.append("\n发送「我的监控」可调整提醒。")
    return {
        "chat_id": watch.user.telegram_id, "text": "".join(message.parts),
        "entities": message.entities, "reply_markup": None,
    }
