"""处理用户主动发起的充值输入和兼容命令。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.utils import timezone

from botcore.bot.commerce_navigation import MISSING_IDENTITY, menu_reply
from botcore.bot.recharge_drafts import recharge_drafts, recharge_entries
from botcore.bot.transport import is_valid_update_id
from botcore.bot.wallet_menu import SOURCES, recharge_detail, recharge_guide, wallet_key
from botcore.commerce.models import ShopRechargeDraft
from botcore.commerce.recharges import TX_ID_PATTERN, RechargeError, recharge_history, submit_recharge
from botcore.commerce.services import ShopError, ShopOwner
from botcore.models import TelegramBotButton

if TYPE_CHECKING:
    from botcore.bot.updates import MessageUpdate, Reply
    from botcore.models import TelegramBot


def _submit(
    message: MessageUpdate, owner: ShopOwner, tx_id: str, draft: ShopRechargeDraft | None,
) -> Reply:
    chat_id = owner.telegram_user_id
    entry = recharge_entries(owner.bot_id).first()
    button = entry
    if draft is not None:
        button = TelegramBotButton.objects.filter(
            pk=draft.button_id, bot_id=owner.bot_id, enabled=True, module=draft.module,
        ).first()
        if draft.expires_at <= timezone.now() or button is None or button.module not in SOURCES or entry is None:
            draft.delete()
            return menu_reply(chat_id, "本次充值输入已失效，请重新打开充值并核对收款地址。")
    if button is None:
        return menu_reply(chat_id, "此机器人未启用商城或充值。")
    if (
        not TX_ID_PATTERN.fullmatch(tx_id) or message.message.get("is_automatic_forward")
        or any(key.startswith("forward_") for key in message.message)
    ):
        hint = "请直接发送 64 位十六进制交易哈希，或发送 /cancel 取消输入。" if draft else (
            "发送 /shop_recharge 和 64 位十六进制交易哈希提交充值凭证。"
        )
        return menu_reply(chat_id, hint)
    if draft is not None:
        draft.delete()
    try:
        record = submit_recharge(owner, tx_id=tx_id, expected_address=draft.receiving_address if draft else None)
    except (RechargeError, ShopError) as exc:
        return menu_reply(chat_id, str(exc), [[
            wallet_key(button, "重新查看充值地址", "deposit"), wallet_key(button, "充值记录", "history", 1),
        ]])
    return recharge_detail(owner, button, record)


def recharge_input_reply(message: MessageUpdate, bot_id: int, telegram_bot_id: int) -> Reply | None:
    """仅主动输入期间创建申请。手动重发已登记的哈希只回显本人原申请。"""
    owner = ShopOwner(bot_id, telegram_bot_id, message.private_user_id)
    draft = recharge_drafts(bot_id, telegram_bot_id, owner.telegram_user_id).first()
    is_hash = TX_ID_PATTERN.fullmatch(message.text)
    if draft is not None:
        if draft.expires_at <= timezone.now() and not is_hash:
            draft.delete()
            return None
        return _submit(message, owner, message.text, draft)
    if is_hash and not message.message.get("reply_to_message"):
        existing = recharge_history(owner).filter(tx_id=message.text.lower()).first()
        if existing is not None:
            button = recharge_entries(bot_id).first()
            if button is not None:
                return recharge_detail(owner, button, existing)
            return menu_reply(owner.telegram_user_id, f"这笔充值申请已登记，状态为「{existing.get_status_display()}」。")
    return None


def recharge_command_reply(message: MessageUpdate, bot: TelegramBot, telegram_bot_id: int) -> Reply:
    user_id = message.private_user_id
    if user_id is None:
        return menu_reply(message.chat_id, "请在机器人私聊提交充值凭证。")
    if not is_valid_update_id(telegram_bot_id):
        return menu_reply(user_id, MISSING_IDENTITY)
    owner = ShopOwner(bot.pk, telegram_bot_id, user_id)
    arguments = message.text.split(maxsplit=1)
    drafts = recharge_drafts(bot.pk, telegram_bot_id, user_id)
    if len(arguments) == 1:
        drafts.delete()
        button = recharge_entries(bot.pk).first()
        if button is None:
            return menu_reply(user_id, "此机器人未启用商城或充值。")
        return recharge_guide(owner, button)
    return _submit(message, owner, arguments[1], drafts.first())
