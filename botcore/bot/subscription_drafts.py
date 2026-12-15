"""地址监听与号码监控共用用户身份和一份限时输入，避免同一条文字被多次消费。"""

from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

from django.db.models import QuerySet
from django.utils import timezone

from botcore.models import SupportReplyDraft, TelegramBotButton, TelegramUser, TronSubscription, TronSubscriptionDraft


DRAFT_DURATION = timedelta(minutes=10)


@dataclass(frozen=True)
class SubscriptionOwner:
    """以配置机器人、Telegram 机器人身份和用户限定私聊操作。"""

    bot_id: int
    telegram_bot_id: int
    user: TelegramUser

    @property
    def chat_id(self) -> int:
        return self.user.telegram_id

    def subscriptions(self) -> QuerySet[TronSubscription]:
        return TronSubscription.objects.filter(
            bot_id=self.bot_id, telegram_bot_id=self.telegram_bot_id, user=self.user,
        )

    def drafts(self) -> QuerySet[TronSubscriptionDraft]:
        return TronSubscriptionDraft.objects.filter(
            bot_id=self.bot_id, telegram_bot_id=self.telegram_bot_id, telegram_user_id=self.chat_id,
        )

    def clear_support_draft(self) -> None:
        SupportReplyDraft.objects.filter(
            bot_id=self.bot_id, telegram_bot_id=self.telegram_bot_id, admin_chat_id=self.chat_id,
        ).delete()


def begin_subscription_input(
    owner: SubscriptionOwner,
    button: TelegramBotButton | None,
    action: str,
    subscription: TronSubscription | None = None,
    metric: str = "",
) -> TronSubscriptionDraft:
    owner.clear_support_draft()
    draft, _ = TronSubscriptionDraft.objects.update_or_create(
        bot_id=owner.bot_id, telegram_bot_id=owner.telegram_bot_id, telegram_user_id=owner.chat_id,
        defaults={
            "button": button,
            "button_module": button.module if button else "",
            "action": action,
            "subscription": subscription,
            "metric": metric,
            "nonce": uuid4(),
            "expires_at": timezone.now() + DRAFT_DURATION,
        },
    )
    return draft
