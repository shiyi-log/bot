"""在 Telegram 更新事务内管理私聊充值输入，按用户行与监听、客服互斥。"""

from datetime import timedelta

from django.db.models import QuerySet
from django.utils import timezone

from botcore.bot.button_layout import private_module_entries
from botcore.bot.button_presets import submenu_action_enabled
from botcore.commerce.models import ShopRechargeDraft
from botcore.commerce.services import ShopOwner
from botcore.models import SupportReplyDraft, TelegramBotButton, TelegramUser, TronSubscriptionDraft


DRAFT_MINUTES = 10
RECHARGE_MODULES = (TelegramBotButton.Module.RECHARGE, TelegramBotButton.Module.SHOP)


def recharge_drafts(bot_id: int, telegram_bot_id: int, user_id: int) -> QuerySet[ShopRechargeDraft]:
    return ShopRechargeDraft.objects.filter(bot_id=bot_id, telegram_bot_id=telegram_bot_id, telegram_user_id=user_id)


def deposit_enabled(button: TelegramBotButton) -> bool:
    if button.module == TelegramBotButton.Module.PROFILE:
        return submenu_action_enabled(button, "deposit")
    if button.module == TelegramBotButton.Module.SHOP:
        return submenu_action_enabled(button, "recharges")
    return True


def recharge_entry(owner: ShopOwner) -> TelegramBotButton | None:
    """保留原商城充值入口，也允许只启用独立充值按钮。"""
    entries = private_module_entries(
        owner.bot_id, bot__telegram_id=owner.telegram_bot_id, module__in=RECHARGE_MODULES,
    )
    return next((button for button in entries if deposit_enabled(button)), None)


def begin_recharge(owner: ShopOwner, button: TelegramBotButton, address: str, currency: str) -> None:
    TelegramUser.objects.select_for_update().get_or_create(telegram_id=owner.telegram_user_id)
    scope = {"bot_id": owner.bot_id, "telegram_bot_id": owner.telegram_bot_id}
    SupportReplyDraft.objects.filter(**scope, admin_chat_id=owner.telegram_user_id).delete()
    TronSubscriptionDraft.objects.filter(**scope, telegram_user_id=owner.telegram_user_id).delete()
    ShopRechargeDraft.objects.update_or_create(
        **scope, telegram_user_id=owner.telegram_user_id,
        defaults={
            "currency": currency, "button_id": button.pk, "module": button.module, "receiving_address": address,
            "expires_at": timezone.now() + timedelta(minutes=DRAFT_MINUTES),
        },
    )
