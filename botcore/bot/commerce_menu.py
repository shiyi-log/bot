"""在 Telegram 私聊展示商城与提交余额订单。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING
from uuid import UUID

from django.utils import timezone

from botcore.bot.button_copy import with_callback_text
from botcore.bot.button_presets import render_submenu, submenu_action_enabled
from botcore.bot.commerce_navigation import MAX_PAGE, MISSING_IDENTITY, menu_reply, product_label, read_page
from botcore.bot.order_menu import order_key, order_menu_reply
from botcore.bot.transport import is_valid_update_id
from botcore.bot.wallet_menu import recharge_list, wallet_key
from botcore.commerce.models import ShopProduct
from botcore.commerce.quotes import ShopQuote
from botcore.commerce.services import (
    ShopError,
    ShopOwner,
    format_sun,
    place_order,
    shop_summary,
)
from botcore.models import TelegramBotButton, TelegramUser

if TYPE_CHECKING:
    from botcore.bot.updates import Reply


QUANTITIES = (1, 2, 5, 10)
QUOTE_LIFETIME = timedelta(minutes=10)
QUOTE_CLEANUP_LIMIT = 50
CALLBACK_PATTERN = re.compile(r"shop:([1-9][0-9]{0,18}):([a-z]{1,10})(?::([0-9a-f]+))?(?::([0-9]{1,2}))?")
PAGE_ACTIONS = {"products", "orders", "recharges"}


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


def _home(owner: ShopOwner, button: TelegramBotButton) -> Reply:
    summary = shop_summary(owner)
    text = (
        f"商城\nUSDT 储值余额：{format_sun(summary.usdt_balance_sun)}\n"
        f"TRX 储值余额：{format_sun(summary.trx_balance_sun)}"
    )
    rows = render_submenu(button, {
        "products": _key(button.pk, "商品列表", "products", 1)["callback_data"],
        "orders": order_key(button)["callback_data"],
        "home": wallet_key(button, "我的钱包", "home")["callback_data"],
        "recharges": _key(button.pk, "充值与记录", "recharges", 1)["callback_data"],
    })
    return with_callback_text(button, menu_reply(owner.telegram_user_id, text, rows))


def _products(owner: ShopOwner):
    return ShopProduct.objects.filter(bot_id=owner.bot_id, enabled=True).order_by("pk")


def _product_list(owner: ShopOwner, button_id: int, page: int) -> Reply:
    products, has_next = read_page(_products(owner), page)
    rows = [[_key(button_id, product_label(product.name)[:48], "pick", product.pk)] for product in products]
    text = ["商品列表"]
    for product in products:
        price = f"{format_sun(product.price_sun)} {product.currency}"
        status = " · 已售罄" if product.stock == 0 else ""
        text.append(f"{product_label(product.name)} · {price}{status}")
    if not products:
        text.append("这一页暂无上架商品。")
    return menu_reply(owner.telegram_user_id, "\n".join(text), rows + _page_rows(button_id, "products", page, has_next))


def _pick_product(owner: ShopOwner, button_id: int, product_id: int, quantity: int) -> Reply:
    product = _products(owner).filter(pk=product_id).first()
    back = [_key(button_id, "返回商品列表", "products", 1)]
    if product is None:
        return menu_reply(owner.telegram_user_id, "商品已下架或不存在。", [back])
    stock = "不限" if product.stock is None else str(product.stock)
    price = f"{format_sun(product.price_sun)} {product.currency}"
    if quantity == 0:
        details = [product_label(product.name), f"单价：{price}", f"库存：{stock}"]
        if product.description:
            details.insert(1, product.description[:900])
        options = [
            _key(button_id, f"{option} 件", "quote", product.pk, option)
            for option in QUANTITIES if product.stock is None or option <= product.stock
        ]
        if options:
            details.append("请选择购买数量。")
        return menu_reply(owner.telegram_user_id, "\n".join(details), [options, back] if options else [back])
    if product.stock is not None and product.stock < quantity:
        return menu_reply(owner.telegram_user_id, "商品库存不足。", [back])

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
    text = f"确认订单\n商品：{product_label(quote.product_name)}\n数量：{quote.quantity}\n应扣储值余额：{total}\n报价保留 10 分钟。"
    return menu_reply(owner.telegram_user_id, text, [[_key(button_id, "确认下单", "commit", quote.pk.hex)], back])


def _confirm_order(owner: ShopOwner, button: TelegramBotButton, quote_id: UUID) -> Reply:
    button_id = button.pk
    quote = ShopQuote.objects.filter(
        pk=quote_id, button_id=button_id, telegram_bot_id=owner.telegram_bot_id,
        user__telegram_id=owner.telegram_user_id, expires_at__gt=timezone.now(),
    ).first()
    back = [_key(button_id, "返回商城", "home")]
    if quote is None:
        return menu_reply(owner.telegram_user_id, "报价已失效，请重新选择商品。", [back])
    try:
        order = place_order(
            owner, product_id=quote.product_id, quantity=quote.quantity,
            expected_product_name=quote.product_name, expected_currency=quote.currency,
            expected_price_sun=quote.price_sun, request_id=quote.pk,
        )
    except ShopError as exc:
        if exc.code == "insufficient_balance":
            rows = [[wallet_key(button, "充值", "deposit")]] if submenu_action_enabled(button, "recharges") else []
            return menu_reply(owner.telegram_user_id, str(exc), [*rows, back])
        return menu_reply(owner.telegram_user_id, str(exc), [back])
    text = (
        f"订单已记账。\n订单号：{order.public_id.hex}\n状态：{order.get_status_display()}\n\n"
        f"{product_label(order.product_name)} × {order.quantity}\n实付：{format_sun(order.total_sun)} {order.currency}"
    )
    return menu_reply(owner.telegram_user_id, text, [
        [order_key(button, "查看订单", public_id=order.public_id), wallet_key(button, "余额明细", "ledger", 1)], back,
    ], codes=(order.public_id.hex,))


def shop_menu_reply(
    button: TelegramBotButton, telegram_bot_id: int, telegram_user_id: int, callback: ShopCallback | None,
) -> Reply:
    """路由已验证私聊商城入口及子操作。"""
    if not is_valid_update_id(telegram_bot_id):
        return menu_reply(telegram_user_id, MISSING_IDENTITY)
    owner = ShopOwner(button.bot_id, telegram_bot_id, telegram_user_id)
    if callback is None or callback.action == "home":
        return _home(owner, button)
    match callback.action:
        case "products":
            return _product_list(owner, button.pk, callback.argument)
        case "pick" | "quote":
            return _pick_product(owner, button.pk, callback.argument, callback.quantity)
        case "commit":
            return _confirm_order(owner, button, callback.argument)
        case "orders":
            return order_menu_reply(owner, button, page=callback.argument)
        case "detail":
            return order_menu_reply(owner, button, public_id=callback.argument)
        case "recharges":
            return recharge_list(owner, button, callback.argument, shop_entry=True)
    return menu_reply(telegram_user_id, "商城菜单已失效，请重新打开。")
