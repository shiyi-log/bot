"""从个人中心、商城或独立入口查询本人的订单。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from django.utils import timezone

from botcore.bot.button_presets import submenu_action_enabled
from botcore.bot.commerce_navigation import MAX_PAGE, menu_reply, order_subscription_text, product_label, read_page
from botcore.bot.transport import is_valid_update_id
from botcore.commerce.models import ShopOrder
from botcore.commerce.services import ShopOwner, format_sun, get_order, list_orders
from botcore.models import TelegramBotButton
from botcore.modules import module_enabled

if TYPE_CHECKING:
    from botcore.bot.updates import Reply


ORIGINS = {
    "p": TelegramBotButton.Module.PROFILE,
    "s": TelegramBotButton.Module.SHOP,
    "o": TelegramBotButton.Module.ORDERS,
}
ORIGIN_CODES = {module: code for code, module in ORIGINS.items()}
# 以单字符保留来源，最大按钮编号、四位页码和完整订单 UUID 合计不超过 64 字节。
CALLBACK_PATTERN = re.compile(r"o:([pso]):([1-9][0-9]{0,18}):(back|[1-9][0-9]{0,3})(?::([0-9a-f]{32}))?")


@dataclass(frozen=True)
class OrderCallback:
    button_id: int
    module: str
    action: str
    page: int = 1
    public_id: UUID | None = None


def parse_order_callback(data: str) -> OrderCallback | None:
    match = CALLBACK_PATTERN.fullmatch(data)
    if match is None:
        return None
    origin, identifier, target, order = match.groups()
    button_id = int(identifier)
    if not is_valid_update_id(button_id):
        return None
    module = ORIGINS[origin]
    if target == "back":
        if order or module == TelegramBotButton.Module.ORDERS:
            return None
        return OrderCallback(button_id, module, "back")
    if order:
        return OrderCallback(button_id, module, "detail", int(target), UUID(hex=order))
    return OrderCallback(button_id, module, "list", int(target))


def order_key(
    button: TelegramBotButton, text: str = "我的订单", page: int | str = 1, public_id: UUID | None = None,
) -> dict[str, str]:
    data = f"o:{ORIGIN_CODES[button.module]}:{button.pk}:{page}"
    if public_id is not None:
        data += f":{public_id.hex}"
    return {"text": text, "callback_data": data}


def _order_list(owner: ShopOwner, button: TelegramBotButton, page: int) -> Reply:
    orders, has_next = read_page(list_orders(owner), page)
    lines = [f"我的订单 · 第 {page} 页"]
    keys = []
    for index, order in enumerate(orders, start=1):
        created = timezone.localtime(order.created_at).strftime("%Y-%m-%d %H:%M")
        term = f" · 订阅 {order.subscription_days * order.quantity} 天" if order.subscription_days else ""
        lines.append(
            f"{index}. {product_label(order.product_name)} × {order.quantity}{term}\n"
            f"{format_sun(order.total_sun)} {order.currency} · "
            f"{'商品码兑换' if order.payment_channel == ShopOrder.PaymentChannel.CDK else '储值余额'} · "
            f"{order.get_status_display()} · {created}"
        )
        keys.append(order_key(button, f"{index} · {order.public_id.hex[:8]}", page, order.public_id))
    lines.append("点击下方订单号查看详情。" if orders else "这一页暂无订单。")
    rows = [keys[index:index + 2] for index in range(0, len(keys), 2)]
    navigation = []
    if page > 1:
        navigation.append(order_key(button, "上一页", page - 1))
    navigation.append(order_key(button, "刷新列表", page))
    if has_next and page < MAX_PAGE:
        navigation.append(order_key(button, "下一页", page + 1))
    rows.append(navigation)
    if button.module != TelegramBotButton.Module.ORDERS:
        back = "返回个人中心" if button.module == TelegramBotButton.Module.PROFILE else "返回商城"
        rows.append([order_key(button, back, "back")])
    return menu_reply(owner.telegram_user_id, "\n\n".join(lines), rows)


def _order_detail(owner: ShopOwner, button: TelegramBotButton, page: int, public_id: UUID) -> Reply:
    order = get_order(owner, public_id)
    if button.module != TelegramBotButton.Module.ORDERS and not submenu_action_enabled(button, "orders"):
        label = "返回个人中心" if button.module == TelegramBotButton.Module.PROFILE else "返回商城"
        rows = [[order_key(button, label, "back")]]
    else:
        rows = [[order_key(button, "返回订单列表", page)]]
    if order is None:
        return menu_reply(owner.telegram_user_id, "订单不存在。", rows)
    created = timezone.localtime(order.created_at).strftime("%Y-%m-%d %H:%M %z")
    text = (
        f"订单详情\n订单号：{order.public_id.hex}\n状态：{order.get_status_display()}\n\n"
        f"商品：{product_label(order.product_name)}\n数量：{order.quantity}\n"
        f"单价：{format_sun(order.unit_price_sun)} {order.currency}\n"
        f"商品金额：{format_sun(order.total_sun)} {order.currency}\n"
        f"兑换方式：{'商品码' if order.payment_channel == ShopOrder.PaymentChannel.CDK else '储值余额'}\n\n下单时间：{created}"
    )
    if order.delivered_at is not None:
        delivered = timezone.localtime(order.delivered_at).strftime("%Y-%m-%d %H:%M %z")
        text += f"\n交付时间：{delivered}"
    if order.subscription_days:
        text += f"\n\n{order_subscription_text(order)}"
    rows.insert(0, [order_key(button, "刷新状态", page, public_id)])
    return menu_reply(owner.telegram_user_id, text, rows, codes=(order.public_id.hex,))


def order_menu_reply(
    owner: ShopOwner, button: TelegramBotButton, callback: OrderCallback | None = None, *,
    page: int = 1, public_id: UUID | None = None,
) -> Reply:
    """已校验的私聊入口和旧版商城按钮共用订单快照，详情保留原列表页码。"""
    if not module_enabled("orders"):
        return menu_reply(owner.telegram_user_id, "商城订单已停用。")
    if callback is not None:
        page, public_id = callback.page, callback.public_id
    if public_id is not None:
        return _order_detail(owner, button, page, public_id)
    return _order_list(owner, button, page)
