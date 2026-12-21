"""处理充值金额输入，兼容旧交易哈希的只读查询。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.utils import timezone

from botcore.bot.button_layout import private_module_entries
from botcore.bot.commerce_navigation import MISSING_IDENTITY, menu_reply
from botcore.bot.recharge_drafts import RECHARGE_MODULES, deposit_enabled, recharge_drafts, recharge_entry
from botcore.bot.transport import is_valid_update_id
from botcore.bot.wallet_menu import (
    LEGACY_RECHARGE_NOTICE,
    PAID_NOTICE,
    RECHARGE_PAUSED,
    SOURCES,
    recharge_detail,
    recharge_guide,
    wallet_key,
)
from botcore.commerce.auto_recharge import create_recharge_order
from botcore.commerce.models import ShopCurrency, ShopRechargeDraft
from botcore.commerce.recharges import TX_ID_PATTERN, RechargeError, recharge_history
from botcore.commerce.services import ShopError, ShopOwner
from botcore.modules import module_enabled

if TYPE_CHECKING:
    from botcore.bot.updates import MessageUpdate, Reply
    from botcore.models import TelegramBot


def _submit(message: MessageUpdate, owner: ShopOwner, draft: ShopRechargeDraft) -> Reply | None:
    chat_id = owner.telegram_user_id
    expired = draft.expires_at <= timezone.now()
    if not draft.currency or expired:
        draft.delete()
        if expired and not TX_ID_PATTERN.fullmatch(message.text) and not message.text[:1].isdigit():
            return None
        if not draft.currency:
            return menu_reply(chat_id, LEGACY_RECHARGE_NOTICE)
        return menu_reply(chat_id, "本次充值输入已失效，请重新打开充值。")
    button = next(private_module_entries(
        owner.bot_id, bot__telegram_id=owner.telegram_bot_id, pk=draft.button_id, module=draft.module,
    ), None)
    if (
        draft.currency not in ShopCurrency.values or button is None or button.module not in SOURCES
        or not deposit_enabled(button)
        or (button.module not in RECHARGE_MODULES and recharge_entry(owner) is None)
    ):
        draft.delete()
        return menu_reply(chat_id, "本次充值输入已失效，请重新打开充值。")
    if (
        not message.message.get("text") or message.message.get("is_automatic_forward")
        or any(key.startswith("forward_") for key in message.message)
    ):
        return menu_reply(chat_id, f"请直接输入 {draft.currency} 充值金额，或发送 /cancel 取消输入。")
    try:
        record = create_recharge_order(
            owner, currency=draft.currency, amount_text=message.text, expected_address=draft.receiving_address,
        )
    except (RechargeError, ShopError) as exc:
        if isinstance(exc, RechargeError) and not exc.code:
            return menu_reply(chat_id, f"{exc}\n发送 /cancel 取消输入。", [[wallet_key(button, "充值记录", "history", 1)]])
        draft.delete()
        if isinstance(exc, RechargeError) and exc.code == "verification_unavailable":
            return menu_reply(chat_id, RECHARGE_PAUSED, [[wallet_key(button, "充值记录", "history", 1)]])
        return menu_reply(chat_id, str(exc), [[
            wallet_key(button, "重新充值", "deposit"), wallet_key(button, "充值记录", "history", 1),
        ]])
    draft.delete()
    return recharge_detail(owner, button, record)


def _existing_receipt(owner: ShopOwner, tx_id: str) -> Reply | None:
    record = recharge_history(owner).filter(tx_id=tx_id.lower()).first()
    if record is None:
        return None
    button = recharge_entry(owner)
    if button is None:
        return menu_reply(owner.telegram_user_id, f"这笔充值的状态为「{record.display_status}」。")
    return recharge_detail(owner, button, record)


def recharge_input_reply(message: MessageUpdate, bot_id: int, telegram_bot_id: int) -> Reply | None:
    """仅选择币种后的下一次有效输入创建订单，与更新回执一起提交。"""
    owner = ShopOwner(bot_id, telegram_bot_id, message.private_user_id)
    draft = recharge_drafts(bot_id, telegram_bot_id, owner.telegram_user_id).first()
    if not module_enabled("recharge"):
        # 暂停期间不把旧草稿中的金额或交易哈希转发给客服。
        if (draft and draft.expires_at > timezone.now()) or TX_ID_PATTERN.fullmatch(message.text):
            return menu_reply(owner.telegram_user_id, RECHARGE_PAUSED)
        return None
    if draft is not None:
        return _submit(message, owner, draft)
    if TX_ID_PATTERN.fullmatch(message.text) and not message.message.get("reply_to_message"):
        return _existing_receipt(owner, message.text)
    return None


def recharge_command_reply(message: MessageUpdate, bot: TelegramBot, telegram_bot_id: int) -> Reply:
    user_id = message.private_user_id
    if user_id is None:
        return menu_reply(message.chat_id, "请在机器人私聊中充值。")
    if not is_valid_update_id(telegram_bot_id):
        return menu_reply(user_id, MISSING_IDENTITY)
    owner = ShopOwner(bot.pk, telegram_bot_id, user_id)
    recharge_drafts(bot.pk, telegram_bot_id, user_id).delete()
    arguments = message.text.split(maxsplit=1)
    has_hash = len(arguments) == 2 and TX_ID_PATTERN.fullmatch(arguments[1]) is not None
    if has_hash:
        existing = _existing_receipt(owner, arguments[1])
        if existing is not None:
            return existing
    button = recharge_entry(owner)
    if button is None:
        reply = menu_reply(user_id, "此机器人未启用商城或充值。")
    else:
        reply = recharge_guide(owner, button)
    if has_hash:
        reply["text"] = f"未找到与此交易哈希对应的本人充值记录。{PAID_NOTICE}\n\n{reply['text']}"
    return reply
