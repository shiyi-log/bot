"""在 Telegram 私聊展示商城与提交余额订单。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING
from uuid import UUID

from django.utils import timezone

from botcore.bot.transport import is_valid_update_id
from botcore.commerce.models import ShopProduct
from botcore.commerce.quotes import ShopQuote
from botcore.commerce.services import (
    ShopError,
    ShopOwner,
    format_sun,
    get_order,
    list_orders,
    place_order,
    shop_summary,
)
from botcore.models import TelegramBotButton, TelegramUser

if TYPE_CHECKING:
    from botcore.bot.updates import MessageUpdate, Reply
    from botcore.models import TelegramBot


PAGE_SIZE = 6
MAX_PAGE = 9999
QUANTITIES = (1, 2, 5, 10)
QUOTE_LIFETIME = timedelta(minutes=10)
QUOTE_CLEANUP_LIMIT = 50
CALLBACK_PATTERN = re.compile(r"shop:([1-9][0-9]{0,18}):([a-z]{1,10})(?::([0-9a-f]+))?(?::([0-9]{1,2}))?")
PAGE_ACTIONS = {"products", "orders", "recharges"}
MISSING_IDENTITY = "暂未确认机器人的 Telegram 身份，请稍后重试。"


@dataclass(frozen=True)
class ShopCallback:
    button_id: int
    action: str
    argument: int | UUID | None = None
    quantity: int = 0


def parse_shop_callback(data: str) -> ShopCallback | None:
    """识别商城会话动作并拒绝超出 Telegram 回调上限的数据。"""
    match = CALLBACK_PATTERN.fullmatch(data) if len(data) <= 64 else None
    if match is None:
        return None
    button, action, argument, quantity = match.groups()
    button_id = int(button)
    if not is_valid_update_id(button_id):
        return None
    if action == "home" and argument is None and quantity is None:
        return ShopCallback(button_id, action)
    if action in {"commit", "detail"} and argument and len(argument) == 32 and quantity is None:
        return ShopCallback(button_id, action, UUID(hex=argument))
    if not argument or not argument.isdigit() or len(argument) > 19:
        return None
    identifier = int(argument)
    if action in PAGE_ACTIONS and 1 <= identifier <= MAX_PAGE and quantity is None:
        return ShopCallback(button_id, action, identifier)
    if action == "pick" and is_valid_update_id(identifier) and quantity is None:
        return ShopCallback(button_id, action, identifier)
    if action == "quote" and is_valid_update_id(identifier) and quantity and int(quantity) in QUANTITIES:
        return ShopCallback(button_id, action, identifier, int(quantity))
    return None


def _reply(chat_id: int, text: str, rows: list[list[dict[str, str]]] | None = None) -> Reply:
    return {"chat_id": chat_id, "text": text, "reply_markup": {"inline_keyboard": rows} if rows else None}


def _key(button_id: int, text: str, action: str, *arguments: int | str) -> dict[str, str]:
    data = ":".join(["shop", str(button_id), action, *map(str, arguments)])
    return {"text": text, "callback_data": data}


def _page_rows(button_id: int, action: str, page: int, has_next: bool) -> list[list[dict[str, str]]]:
    navigation = []
    if page > 1:
        navigation.append(_key(button_id, "上一页", action, page - 1))
    if has_next and page < MAX_PAGE:
        navigation.append(_key(button_id, "下一页", action, page + 1))
    home = [_key(button_id, "返回商城", "home")]
    return [navigation, home] if navigation else [home]


def _read_page(queryset, page: int) -> tuple[list, bool]:
    start = (page - 1) * PAGE_SIZE
    entries = list(queryset[start:start + PAGE_SIZE + 1])
    return entries[:PAGE_SIZE], len(entries) > PAGE_SIZE


def _home(owner: ShopOwner, button_id: int) -> Reply:
    summary = shop_summary(owner)
    text = (
        f"商城\nUSDT 储值余额：{format_sun(summary.usdt_balance_sun)}\n"
        f"TRX 储值余额：{format_sun(summary.trx_balance_sun)}"
    )
    rows = [
        [_key(button_id, "商品列表", "products", 1), _key(button_id, "我的订单", "orders", 1)],
        [_key(button_id, "充值与记录", "recharges", 1)],
    ]
    return _reply(owner.telegram_user_id, text, rows)


def _products(owner: ShopOwner):
    return ShopProduct.objects.filter(bot_id=owner.bot_id, enabled=True).order_by("pk")


def _product_list(owner: ShopOwner, button_id: int, page: int) -> Reply:
    products, has_next = _read_page(_products(owner), page)
    rows = [[_key(button_id, product.name[:48], "pick", product.pk)] for product in products]
    text = ["商品列表"]
    for product in products:
        price = f"{format_sun(product.price_sun)} {product.currency}"
        status = " · 已售罄" if product.stock == 0 else ""
        text.append(f"{product.name} · {price}{status}")
    if not products:
        text.append("这一页暂无上架商品。")
    return _reply(owner.telegram_user_id, "\n".join(text), rows + _page_rows(button_id, "products", page, has_next))


def _pick_product(owner: ShopOwner, button_id: int, product_id: int, quantity: int) -> Reply:
    product = _products(owner).filter(pk=product_id).first()
    back = [_key(button_id, "返回商品列表", "products", 1)]
    if product is None:
        return _reply(owner.telegram_user_id, "商品已下架或不存在。", [back])
    stock = "不限" if product.stock is None else str(product.stock)
    price = f"{format_sun(product.price_sun)} {product.currency}"
    if quantity == 0:
        details = [product.name, f"单价：{price}", f"库存：{stock}"]
        if product.description:
            details.insert(1, product.description[:900])
        options = [
            _key(button_id, f"{option} 件", "quote", product.pk, option)
            for option in QUANTITIES if product.stock is None or option <= product.stock
        ]
        if options:
            details.append("请选择购买数量。")
        return _reply(owner.telegram_user_id, "\n".join(details), [options, back] if options else [back])
    if product.stock is not None and product.stock < quantity:
        return _reply(owner.telegram_user_id, "商品库存不足。", [back])

    now = timezone.now()
    expired = list(ShopQuote.objects.filter(expires_at__lte=now).order_by("expires_at").values_list(
        "pk", flat=True,
    )[:QUOTE_CLEANUP_LIMIT])
    if expired:
        ShopQuote.objects.filter(pk__in=expired).delete()
    user, _ = TelegramUser.objects.get_or_create(telegram_id=owner.telegram_user_id)
    quote = ShopQuote.objects.create(
        button_id=button_id, telegram_bot_id=owner.telegram_bot_id, user=user, product=product,
        product_name=product.name,
        quantity=quantity, currency=product.currency, price_sun=product.price_sun, expires_at=now + QUOTE_LIFETIME,
    )
    total = f"{format_sun(quote.price_sun * quote.quantity)} {quote.currency}"
    text = f"确认订单\n商品：{quote.product_name}\n数量：{quote.quantity}\n应扣储值余额：{total}\n报价保留 10 分钟。"
    return _reply(owner.telegram_user_id, text, [[_key(button_id, "确认下单", "commit", quote.pk.hex)], back])


def _confirm_order(owner: ShopOwner, button_id: int, quote_id: UUID) -> Reply:
    quote = ShopQuote.objects.filter(
        pk=quote_id, button_id=button_id, telegram_bot_id=owner.telegram_bot_id,
        user__telegram_id=owner.telegram_user_id, expires_at__gt=timezone.now(),
    ).first()
    back = [_key(button_id, "返回商城", "home")]
    if quote is None:
        return _reply(owner.telegram_user_id, "报价已失效，请重新选择商品。", [back])
    try:
        order = place_order(
            owner, product_id=quote.product_id, quantity=quote.quantity,
            expected_product_name=quote.product_name, expected_currency=quote.currency,
            expected_price_sun=quote.price_sun, request_id=quote.pk,
        )
    except ShopError as exc:
        return _reply(owner.telegram_user_id, str(exc), [back])
    return _reply(owner.telegram_user_id, f"订单已记账。\n订单号：{order.public_id.hex}\n状态：{order.get_status_display()}", [
        [_key(button_id, "查看订单", "detail", order.public_id.hex)], back,
    ])


def _order_list(owner: ShopOwner, button_id: int, page: int) -> Reply:
    orders, has_next = _read_page(list_orders(owner), page)
    rows = [
        [_key(button_id, f"{order.product_name[:28]} · {order.public_id.hex[:8]}", "detail", order.public_id.hex)]
        for order in orders
    ]
    return _reply(owner.telegram_user_id, "我的订单" if orders else "这一页暂无订单。",
                  rows + _page_rows(button_id, "orders", page, has_next))


def _order_detail(owner: ShopOwner, button_id: int, public_id: UUID) -> Reply:
    order = get_order(owner, public_id)
    text = "订单不存在。"
    if order is not None:
        created_at = timezone.localtime(order.created_at).strftime("%Y-%m-%d %H:%M %z")
        text = (
            f"订单详情\n订单号：{order.public_id.hex}\n商品：{order.product_name}\n数量：{order.quantity}\n"
            f"总额：{format_sun(order.total_sun)} {order.currency}\n状态：{order.get_status_display()}\n"
            f"下单时间：{created_at}"
        )
    return _reply(owner.telegram_user_id, text, [[_key(button_id, "返回订单列表", "orders", 1)]])


def _recharge_list(owner: ShopOwner, button_id: int, page: int) -> Reply:
    from botcore.commerce.recharges import get_receiving_address, list_recharges

    records = list(list_recharges(owner, limit=PAGE_SIZE + 1, offset=(page - 1) * PAGE_SIZE))
    text = ["充值与记录"]
    address = get_receiving_address(owner)
    if address is None:
        text.append("当前机器人未开放充值，请联系管理员。")
    else:
        text.extend([
            f"TRON 主网收款地址：{address}",
            "支持 TRX 和 TRC20 USDT。转账后发送 /shop_recharge 交易哈希，工作人员核验后入账。",
        ])
    for recharge in records[:PAGE_SIZE]:
        detail = f" · {format_sun(recharge.amount_sun)} {recharge.currency}" if recharge.amount_sun is not None else ""
        text.append(f"{recharge.tx_id} · {recharge.get_status_display()}{detail}")
    if not records:
        text.append("这一页暂无充值记录。")
    return _reply(owner.telegram_user_id, "\n".join(text), _page_rows(button_id, "recharges", page, len(records) > PAGE_SIZE))


def shop_menu_reply(
    button: TelegramBotButton, telegram_bot_id: int, telegram_user_id: int, callback: ShopCallback | None,
) -> Reply:
    """路由已验证私聊商城入口及子操作。"""
    if not is_valid_update_id(telegram_bot_id):
        return _reply(telegram_user_id, MISSING_IDENTITY)
    owner = ShopOwner(button.bot_id, telegram_bot_id, telegram_user_id)
    if callback is None or callback.action == "home":
        return _home(owner, button.pk)
    match callback.action:
        case "products":
            return _product_list(owner, button.pk, callback.argument)
        case "pick" | "quote":
            return _pick_product(owner, button.pk, callback.argument, callback.quantity)
        case "commit":
            return _confirm_order(owner, button.pk, callback.argument)
        case "orders":
            return _order_list(owner, button.pk, callback.argument)
        case "detail":
            return _order_detail(owner, button.pk, callback.argument)
        case "recharges":
            return _recharge_list(owner, button.pk, callback.argument)
    return _reply(telegram_user_id, "商城菜单已失效，请重新打开。")


def recharge_command_reply(message: MessageUpdate, bot: TelegramBot, telegram_bot_id: int) -> Reply:
    """登记已有链上转账凭证供工作人员核对。"""
    from botcore.commerce.recharges import RechargeError, TX_ID_PATTERN, submit_recharge

    user_id = message.private_user_id
    if user_id is None:
        return _reply(message.chat_id, "请在机器人私聊提交充值凭证。")
    if not TelegramBotButton.objects.filter(
        bot=bot, bot__enabled=True, module=TelegramBotButton.Module.SHOP, enabled=True,
    ).exists():
        return _reply(user_id, "此机器人未启用商城。")
    if not is_valid_update_id(telegram_bot_id):
        return _reply(user_id, MISSING_IDENTITY)
    arguments = message.message["text"].split()
    if len(arguments) != 2 or TX_ID_PATTERN.fullmatch(arguments[1]) is None:
        return _reply(user_id, "发送 /shop_recharge 和 64 位十六进制交易哈希提交充值凭证。")
    try:
        submit_recharge(ShopOwner(bot.pk, telegram_bot_id, user_id), tx_id=arguments[1])
    except (RechargeError, ShopError) as exc:
        return _reply(user_id, str(exc))
    return _reply(user_id, "已登记充值凭证。请在商城的「充值与记录」查看审核进度。")
