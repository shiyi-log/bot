"""按当前机器人的私聊关系管理个人 Bark 设备。管理员不能代替本人授权外发。"""

from dataclasses import dataclass
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from botcore.bot.broadcasts import audience
from botcore.bot.transport import is_valid_update_id, telegram_bot_id_from_token
from botcore.crypto import decrypt_text
from botcore.models import BarkBinding, BarkPersonalNotice, BarkSetupDraft, TelegramBot, TelegramUser
from botcore.modules import module_enabled
from botcore.network import network_enabled
from botcore.private_notices.models import NoticePreference
from botcore.services.bark import parse_device_key
from botcore.services.bark_content import content_owner, content_state
from botcore.services.managed_writes import managed_write
from botcore.tron.persistence import reserve_sqlite_write


class DeviceConflict(Exception):
    """设备、机器人身份或授权状态发生变化。"""


class PrivateChatRequired(Exception):
    """当前用户没有与该机器人身份匹配的有效私聊记录。"""


class BarkNetworkDisabled(Exception):
    """当前部署未开启个人 Bark 服务。"""


@sensitive_variables()
def masked_device_key(binding: BarkBinding | None) -> str | None:
    if not binding:
        return None
    try:
        # 无法解密或不足八位的历史记录不返回任何片段。
        key = parse_device_key(decrypt_text(binding.device_key))
    except ValueError:
        return None
    return "•" * 8 + key[-4:]


@dataclass
class DeviceSettings:
    bot: TelegramBot
    user: TelegramUser
    binding: BarkBinding | None
    preference: NoticePreference

    @property
    def revision(self) -> str:
        state = [self.bot.pk, self.bot.telegram_id, self.user.pk, self.user.telegram_id]
        if binding := self.binding:
            state.extend([
                binding.pk, binding.version.hex, binding.enabled, binding.private_account_id,
                content_state(binding, self.preference).revision,
            ])
        elif self.preference.pk:
            # 本人绑定后又解绑，初次读取的空设备表单同样必须失效。
            state.append(self.preference.revision.hex)
        return salted_hmac("botcore.bark.device", str(state), algorithm="sha256").hexdigest()

    def public_data(self, *, can_edit: bool) -> dict:
        binding = self.binding
        return {
            "bot": self.bot.pk, "user": self.user.pk, "revision": self.revision,
            "can_edit": can_edit and network_enabled("bark"),
            "bound": binding is not None, "enabled": bool(binding and binding.enabled),
            "masked_key": masked_device_key(binding),
            "private_enabled": bool(binding and binding.private_account_id and binding.private_since),
        }


def read_device(bot_id: int, user_id: int, *, lock: bool = False) -> DeviceSettings:
    def rows(queryset):
        return queryset.select_for_update() if lock else queryset

    bot = rows(TelegramBot.objects).get(pk=bot_id)
    if not bot.enabled or not is_valid_update_id(bot.telegram_id) or (
        telegram_bot_id_from_token(bot.resolve_token()) != bot.telegram_id
    ):
        raise DeviceConflict("请确认机器人已启用并完成身份同步。")
    user = rows(TelegramUser.objects).get(pk=user_id, is_active=True, is_bot=False, telegram_id__gt=0)
    if not rows(audience(bot.pk, bot.telegram_id)).filter(user=user).exists():
        raise PrivateChatRequired
    binding = rows(BarkBinding.objects).filter(bot=bot, telegram_bot_id=bot.telegram_id, user=user).first()
    if binding:
        binding.user = user
    owner = {"bot": bot, "telegram_bot_id": bot.telegram_id, "owner_id": user.telegram_id}
    preference = rows(NoticePreference.objects).filter(**owner).first() or NoticePreference(**owner)
    return DeviceSettings(bot, user, binding, preference)


@managed_write(DeviceConflict)
@sensitive_variables()
def change_device(bot_id: int, user_id: int, *, operator_id: int, revision: str, device_key: str) -> DeviceSettings:
    reserve_sqlite_write(TelegramBot.objects.filter(pk=bot_id), "enabled")
    if not get_user_model().objects.select_for_update().filter(
        pk=operator_id, is_active=True, is_staff=True, is_superuser=True,
    ).exists() or not module_enabled("directory", "bark"):
        raise PermissionDenied("当前账号或模块不允许修改 Bark 设备。")
    if not network_enabled("bark"):
        raise BarkNetworkDisabled

    current = read_device(bot_id, user_id, lock=True)
    if not constant_time_compare(current.revision, revision):
        raise DeviceConflict("Bark 设备或授权已变更，请重新加载后再保存。")
    key = parse_device_key(device_key)
    binding = current.binding
    if binding and constant_time_compare(decrypt_text(binding.device_key), key):
        return current

    owner = {"bot": current.bot, "telegram_bot_id": current.bot.telegram_id, "user": current.user}
    now = timezone.now()
    # 对方可能正在旧输入框中发送裸密钥。保留已激活的过期草稿，供机器人拦截下一条输入。
    BarkSetupDraft.objects.filter(**owner).update(expires_at=now)
    if binding:
        # 保留消息去重记录，立即撤销旧租约。Redis 监控任务按原设备版本复核后丢弃。
        BarkPersonalNotice.objects.filter(binding=binding).update(
            next_attempt_at=None, lease_id=None, private_preview=None,
        )
    preference = current.preference
    binding = binding or BarkBinding(**owner)
    binding.device_key = key
    binding.version = uuid4()
    binding.enabled = False
    binding.enabled_since = now
    binding.private_account = binding.private_since = None
    binding.save()
    if not preference.pk:
        preference, _ = NoticePreference.objects.select_for_update().get_or_create(**content_owner(binding))
    preference.rules.pop("bark_content", None)
    preference.rules["bark_pending_device"] = binding.version.hex
    preference.revision = uuid4()
    preference.save(update_fields=["rules", "revision"])
    current.preference = preference
    current.binding = binding
    return current
