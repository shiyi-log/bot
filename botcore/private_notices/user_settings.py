"""按当前机器人和目录用户一次读取或保存通知类别与已有地址订阅。"""

import json
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from botcore.bot.subscription_drafts import SubscriptionOwner
from botcore.bot.transport import is_valid_update_id, telegram_bot_id_from_token
from botcore.models import BarkBinding, TelegramBot, TelegramUser, TronAddress, TronSubscription
from botcore.modules import module_enabled
from botcore.private_notices.models import NoticePreference
from botcore.private_notices.switches import apply_switch_changes
from botcore.services.bark_content import ContentState, apply_content_change, content_state
from botcore.tron.persistence import reserve_sqlite_write
from botcore.tron.subscription_settings import METRICS, apply_subscription_changes


class NotificationConflict(Exception):
    """配置在后台打开后已变更。"""


@dataclass
class UserNotificationSettings:
    owner: SubscriptionOwner
    preference: NoticePreference
    subscriptions: list[TronSubscription]
    bark_binding: BarkBinding | None = None

    @property
    def bark_content(self) -> ContentState | None:
        return content_state(self.bark_binding, self.preference) if self.bark_binding else None

    @property
    def revision(self) -> str:
        # 初次打开机器人菜单只会创建空规则，不应使后台草稿失效。暂停后恢复则要区分新的生效时间。
        state = [
            self.owner.bot_id, self.owner.telegram_bot_id, self.owner.user.pk, self.owner.chat_id,
            self.preference.revision.hex if self.preference.rules else None,
            [
                [
                    item.pk, item.address.address, item.address.enabled, item.incoming_only,
                    str(item.transfer_started_at), str(item.resource_started_at),
                    *(getattr(item, field) for _, field in METRICS.values()),
                ]
                for item in self.subscriptions
            ],
        ]
        if content := self.bark_content:
            state.append(content.revision)
        return salted_hmac("botcore.user-notifications", json.dumps(state), algorithm="sha256").hexdigest()


def read_notification_settings(bot_id: int, user_id: int, *, lock: bool = False) -> UserNotificationSettings:
    bots = TelegramBot.objects.filter(pk=bot_id)
    users = TelegramUser.objects.filter(pk=user_id, bots__bot_id=bot_id, is_bot=False, telegram_id__gt=0)
    if lock:
        reserve_sqlite_write(bots, "enabled")
        bots = bots.select_for_update()
        users = users.select_for_update()
    bot = bots.get()
    user = users.get()
    token = bot.resolve_token()
    if not is_valid_update_id(bot.telegram_id) or (token and telegram_bot_id_from_token(token) != bot.telegram_id):
        raise ValueError("机器人身份尚未确认，请待机器人同步身份后再设置。")
    owner = SubscriptionOwner(bot.pk, bot.telegram_id, user)
    identity = {"bot_id": bot.pk, "telegram_bot_id": bot.telegram_id, "owner_id": user.telegram_id}
    binding = None
    if bot.enabled and user.is_active and module_enabled("accounts", "bark"):
        # 与机器人一致，先锁本人再锁设备、偏好。后台不加载设备密钥。
        devices = BarkBinding.objects.filter(bot=bot, telegram_bot_id=bot.telegram_id, user=user, enabled=True)
        if lock:
            devices = devices.select_for_update()
        binding = devices.only("bot_id", "telegram_bot_id", "user_id", "version", "private_since").first()
        if binding:
            binding.user = user
    preferences = NoticePreference.objects.filter(**identity)
    entries = owner.subscriptions().order_by("pk")
    if lock:
        preferences = preferences.select_for_update()
        # 与机器人和后台地址管理遵循相同顺序，先按主键锁地址，再锁订阅。
        address_ids = list(entries.values_list("address_id", flat=True))
        list(TronAddress.objects.filter(pk__in=address_ids).order_by("pk").select_for_update().values_list("pk", flat=True))
        entries = entries.select_for_update()
    preference = preferences.first() or NoticePreference(**identity)
    return UserNotificationSettings(owner, preference, list(entries.select_related("address")), binding)


@transaction.atomic
def update_notification_settings(
    bot_id: int, user_id: int, *, revision: str, switches: dict[str, bool],
    subscriptions: dict[int, dict[str, bool | int]], bark_content: str | None = None,
) -> UserNotificationSettings:
    settings = read_notification_settings(bot_id, user_id, lock=True)
    if not constant_time_compare(settings.revision, revision):
        raise NotificationConflict("通知参数已变更，请重新加载后再保存。")
    entries = {entry.pk: entry for entry in settings.subscriptions}
    if not entries.keys() >= subscriptions.keys():
        raise TronSubscription.DoesNotExist
    if bark_content is not None and settings.bark_binding is None:
        raise ValueError("请先确认本人的 Bark 设备已启用。")
    if not settings.preference.pk and (not all(switches.values()) or bark_content is not None):
        # 若机器人在初次读取后创建了偏好，再核对一次版本。
        settings.preference, created = NoticePreference.objects.select_for_update().get_or_create(
            bot_id=bot_id, telegram_bot_id=settings.owner.telegram_bot_id, owner_id=settings.owner.chat_id,
        )
        if not created and not constant_time_compare(settings.revision, revision):
            raise NotificationConflict("通知参数已变更，请重新加载后再保存。")
    if switches:
        apply_switch_changes(settings.preference, switches)
    if settings.bark_binding and bark_content is not None:
        apply_content_change(settings.bark_binding, settings.preference, bark_content, confirmed=False)
    for entry_id, changes in subscriptions.items():
        entry = entries[entry_id]
        changed_metrics = [
            metric for metric, (_, field) in METRICS.items()
            if f"{metric}_threshold" in changes and changes[f"{metric}_threshold"] != getattr(entry, field)
        ]
        apply_subscription_changes(entry, changes)
        if changed_metrics:
            # 留下过期草稿供机器人提示，避免稍后发来的旧输入覆盖新值或被误转给客服。
            settings.owner.drafts().filter(
                subscription_id=entry_id, action="set_threshold", metric__in=changed_metrics,
            ).update(expires_at=timezone.now())
    return settings
