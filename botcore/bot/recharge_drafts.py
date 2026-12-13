"""在 Telegram 更新事务内管理私聊充值输入，按用户行与监听、客服互斥。"""

from datetime import timedelta

from django.db.models import QuerySet
from django.utils import timezone

from botcore.commerce.models import ShopRechargeDraft
from botcore.commerce.services import ShopOwner
from botcore.models import SupportReplyDraft, TelegramBotButton, TelegramUser, TronSubscriptionDraft


DRAFT_MINUTES = 10


def recharge_drafts(bot_id: int, telegram_bot_id: int, user_id: int) -> QuerySet[ShopRechargeDraft]:
    return ShopRechargeDraft.objects.filter(bot_id=bot_id, telegram_bot_id=telegram_bot_id, telegram_user_id=user_id)


def recharge_entries(bot_id: int) -> QuerySet[TelegramBotButton]:
    """保留原商城充值入口，也允许只启用独立充值按钮。"""
    return TelegramBotButton.objects.filter(
        bot_id=bot_id, bot__enabled=True, enabled=True,
        module__in=[TelegramBotButton.Module.RECHARGE, TelegramBotButton.Module.SHOP],
    )


def begin_recharge(owner: ShopOwner, button: TelegramBotButton, address: str) -> None:
    TelegramUser.objects.select_for_update().get_or_create(telegram_id=owner.telegram_user_id)
    scope = {"bot_id": owner.bot_id, "telegram_bot_id": owner.telegram_bot_id}
    SupportReplyDraft.objects.filter(**scope, admin_chat_id=owner.telegram_user_id).delete()
    TronSubscriptionDraft.objects.filter(**scope, telegram_user_id=owner.telegram_user_id).delete()
    ShopRechargeDraft.objects.update_or_create(
        **scope, telegram_user_id=owner.telegram_user_id,
        defaults={
            "button_id": button.pk, "module": button.module, "receiving_address": address,
            "expires_at": timezone.now() + timedelta(minutes=DRAFT_MINUTES),
        },
    )
