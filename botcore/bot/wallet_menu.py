"""个人中心、独立按钮和商城共用的私聊钱包。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from django.utils import timezone

from botcore.bot.button_copy import with_callback_text
from botcore.bot.button_presets import submenu_action_enabled
from botcore.bot.commerce_navigation import MAX_PAGE, menu_reply, product_label, read_page
from botcore.bot.recharge_drafts import DRAFT_MINUTES, begin_recharge, recharge_entries
from botcore.bot.transport import is_valid_update_id
from botcore.commerce.recharges import (
    MAX_PENDING_RECHARGES,
    ShopRechargeRequest,
    get_receiving_address,
    recharge_history,
)
from botcore.commerce.services import ShopOwner, format_sun, list_ledger_entries, shop_summary
from botcore.models import TelegramBotButton

if TYPE_CHECKING:
    from botcore.bot.updates import Reply


Module = TelegramBotButton.Module
SOURCES = {Module.PROFILE: "p", Module.SHOP: "s", Module.RECHARGE: "r", Module.BALANCE: "b"}
MODULES = {code: module for module, code in SOURCES.items()}
CALLBACK = re.compile(r"w:([psrb]):([1-9][0-9]{0,18}):([a-z]+)(?::([a-zA-Z0-9]+))?(?::([1-9][0-9]{0,3}))?")


@dataclass(frozen=True)
class WalletCallback:
    button_id: int
    module: str
    action: str
    page: int = 1
    record_id: int | None = None
    address: str = ""


def parse_wallet_callback(data: str) -> WalletCallback | None:
    match = CALLBACK.fullmatch(data) if len(data) <= 64 else None
    if not match:
        return None
    source, raw_id, action, argument, page = match.groups()
    button_id = int(raw_id)
    module = MODULES[source]
    if not is_valid_update_id(button_id):
        return None
    if argument is None and (action in {"home", "deposit"} or action == "back" and source in {"p", "s"}):
        return WalletCallback(button_id, module, action)
    if action == "add" and argument and len(argument) == 34 and page is None:
        return WalletCallback(button_id, module, action, address=argument)
    if not argument or not argument.isdigit() or argument.startswith("0"):
        return None
    number = int(argument)
    if action in {"ledger", "history"} and number <= MAX_PAGE and page is None:
        return WalletCallback(button_id, module, action, page=number)
    if action == "receipt" and page and is_valid_update_id(number):
        return WalletCallback(button_id, module, action, page=int(page), record_id=number)
    return None


def wallet_key(button: TelegramBotButton, text: str, action: str, *args: str | int) -> dict[str, str]:
    data = ":".join(("w", SOURCES[button.module], str(button.pk), action, *map(str, args)))
    return {"text": text, "callback_data": data}


def _profile_action(button: TelegramBotButton, action: str) -> bool:
    return button.module != Module.PROFILE or submenu_action_enabled(button, action)


def _deposit_keys(button: TelegramBotButton):
    return [wallet_key(button, "充值", "deposit")] if _profile_action(button, "deposit") else []


def _wallet_back(button: TelegramBotButton):
    if button.module in {Module.PROFILE, Module.SHOP} and not submenu_action_enabled(button, "home"):
        label = "返回个人中心" if button.module == Module.PROFILE else "返回商城"
        return [wallet_key(button, label, "back")]
    return [wallet_key(button, "返回钱包", "home")]


def _pagination(button: TelegramBotButton, action: str, page: int, has_next: bool):
    row = []
    if page > 1:
        row.append(wallet_key(button, "上一页", action, page - 1))
    if has_next and page < MAX_PAGE:
        row.append(wallet_key(button, "下一页", action, page + 1))
    return [row] if row else []


def _time(value: datetime) -> str:
    return timezone.localtime(value).strftime("%Y-%m-%d %H:%M %z")


def _balances(owner: ShopOwner) -> str:
    summary = shop_summary(owner)
    return f"可用余额\n{format_sun(summary.trx_balance_sun)} TRX  ·  {format_sun(summary.usdt_balance_sun)} USDT"


def _pending(owner: ShopOwner) -> int:
    return recharge_history(owner).filter(status=ShopRechargeRequest.Status.PENDING).count()


def _deposit_destination(owner: ShopOwner) -> tuple[str | None, str]:
    address = get_receiving_address(owner) if recharge_entries(owner.bot_id).exists() else None
    if not address:
        return None, "当前机器人暂未开放充值。已提交的申请仍可在充值记录中查看。"
    if _pending(owner) >= MAX_PENDING_RECHARGES:
        return None, "待审核申请已达上限，请等待审核完成后再充值。"
    return address, ""


def _home(owner: ShopOwner, button: TelegramBotButton) -> Reply:
    text = f"我的钱包\n\n{_balances(owner)}\n\n充值待审核：{_pending(owner)} 笔\n余额仅用于当前机器人的商城消费。"
    ledger = [wallet_key(button, "余额明细", "ledger", 1)] if _profile_action(button, "ledger") else []
    rows = [
        [*_deposit_keys(button), wallet_key(button, "充值记录", "history", 1)],
        [*ledger, wallet_key(button, "刷新余额", "home")],
    ]
    if button.module in {Module.PROFILE, Module.SHOP}:
        rows.append([wallet_key(button, "返回个人中心" if button.module == Module.PROFILE else "返回商城", "back")])
    return menu_reply(owner.telegram_user_id, text, rows)


def _ledger(owner: ShopOwner, button: TelegramBotButton, page: int) -> Reply:
    entries, has_next = read_page(list_ledger_entries(owner).select_related("order"), page)
    lines = [f"余额明细 · 第 {page} 页", _balances(owner)]
    identifiers = []
    for entry in entries:
        signed = ("+" if entry.amount_sun > 0 else "") + format_sun(entry.amount_sun)
        item = f"{entry.get_kind_display()}  {signed} {entry.currency}"
        if entry.order and entry.order.account_id == entry.account_id:
            order = entry.order
            item += f"\n{product_label(order.product_name)} × {order.quantity}\n订单号：{order.public_id.hex}"
            identifiers.append(order.public_id.hex)
        lines.append(f"{item}\n{_time(entry.created_at)}")
    if not entries:
        lines.append("这一页暂无余额变动。")
    rows = _pagination(button, "ledger", page, has_next)
    rows.append([*_deposit_keys(button), *_wallet_back(button)])
    return menu_reply(owner.telegram_user_id, "\n\n".join(lines), rows, codes=tuple(identifiers))


def recharge_guide(
    owner: ShopOwner, button: TelegramBotButton, *, address_seen: str = "", entry: bool = False,
) -> Reply:
    """只有用户明确选择提交并核对当前入口后才接管下一条私聊输入。"""
    address, reason = _deposit_destination(owner)
    rows = [[wallet_key(button, "充值记录", "history", 1), *_wallet_back(button)]]
    if not address:
        return menu_reply(owner.telegram_user_id, reason, rows)
    if address_seen:
        if address_seen != address:
            return menu_reply(owner.telegram_user_id, "收款地址已变更，请重新核对。已转出的交易请联系管理员核实。", [
                [wallet_key(button, "重新查看充值地址", "deposit")], *rows,
            ])
        begin_recharge(owner, button, address)
        text = (
            f"提交充值凭证\n\n收款地址\n{address}\n\n"
            f"请在 {DRAFT_MINUTES} 分钟内直接发送 64 位十六进制交易哈希（TXID）。\n"
            "仅发送交易哈希，请勿发送私钥、助记词或截图。\n发送 /cancel 取消输入。"
        )
        return menu_reply(owner.telegram_user_id, text, [_wallet_back(button)], codes=(address,))
    text = (
        "钱包充值\n\n网络：TRON 主网\n支持币种：TRX、USDT（TRC20）\n\n"
        f"收款地址（点击复制）\n{address}\n\n"
        "请核对网络、币种和收款地址。转账完成后，点击下方「提交交易哈希」。\n"
        "工作人员核实到账和归属后才会入账，同一笔交易无需重复提交。"
    )
    rows.insert(0, [wallet_key(button, "提交交易哈希", "add", address)])
    reply = menu_reply(owner.telegram_user_id, text, rows, codes=(address,))
    return with_callback_text(button, reply) if entry else reply


def recharge_list(owner: ShopOwner, button: TelegramBotButton, page: int, *, show_address: bool = False) -> Reply:
    records, has_next = read_page(recharge_history(owner), page)
    lines = [f"充值记录 · 第 {page} 页"]
    rows = []
    address = None
    if show_address:
        address, reason = _deposit_destination(owner)
        lines.append(f"TRON 主网收款地址（TRX、TRC20 USDT）\n{address}" if address else reason)
    for record in records:
        status = record.get_status_display()
        if record.amount_sun is not None:
            status += f" · {format_sun(record.amount_sun)} {record.currency}"
        label = f"{record.tx_id[:6]}…{record.tx_id[-6:]} · {status}"
        rows.append([wallet_key(button, label, "receipt", record.pk, page)])
        if show_address:
            lines.append(f"{record.tx_id} · {status}")
    if not records:
        lines.append("这一页暂无充值记录。")
    else:
        lines.append("点击记录查看交易哈希、收款地址和审核进度。")
    rows.extend(_pagination(button, "history", page, has_next))
    rows.append([*_deposit_keys(button), *_wallet_back(button)])
    return menu_reply(owner.telegram_user_id, "\n\n".join(lines), rows, codes=(address,) if address else ())


def recharge_detail(
    owner: ShopOwner, button: TelegramBotButton, record: ShopRechargeRequest | None, page: int = 1,
) -> Reply:
    rows = [[wallet_key(button, "充值记录", "history", page), *_wallet_back(button)]]
    if record is None:
        return menu_reply(owner.telegram_user_id, "未找到这笔充值申请。", rows)
    lines = [
        f"充值详情 · {record.get_status_display()}",
        f"交易哈希（TXID）\n{record.tx_id}",
        f"提交时的收款地址\n{record.receiving_address}",
        f"提交时间：{_time(record.created_at)}",
    ]
    if record.reviewed_at:
        lines.append(f"审核时间：{_time(record.reviewed_at)}")
    if record.status == ShopRechargeRequest.Status.CREDITED:
        lines.extend([f"已入账：+{format_sun(record.amount_sun)} {record.currency}", _balances(owner)])
    elif record.status == ShopRechargeRequest.Status.REJECTED:
        lines.append("本次申请未入账。如有疑问，请向客服提供交易哈希核实。")
    else:
        lines.append("已登记充值凭证。请等待人工审核，无需重复提交。")
    rows.insert(0, [wallet_key(button, "刷新进度", "receipt", record.pk, page)])
    return menu_reply(owner.telegram_user_id, "\n\n".join(lines), rows, codes=(record.tx_id, record.receiving_address))


def wallet_menu_reply(owner: ShopOwner, button: TelegramBotButton, callback: WalletCallback | None) -> Reply:
    if callback is None:
        if button.module == Module.BALANCE:
            return with_callback_text(button, _ledger(owner, button, 1))
        return recharge_guide(owner, button, entry=True)
    match callback.action:
        case "deposit" | "add":
            return recharge_guide(owner, button, address_seen=callback.address)
        case "ledger":
            return _ledger(owner, button, callback.page)
        case "history":
            return recharge_list(owner, button, callback.page)
        case "receipt":
            record = recharge_history(owner).filter(pk=callback.record_id).first()
            return recharge_detail(owner, button, record, callback.page)
        case _:
            return _home(owner, button)
