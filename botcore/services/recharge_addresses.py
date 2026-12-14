"""按当前机器人身份保存收款配置，保留旧身份的历史地址。"""

from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction

from botcore.commerce.recharges import ShopReceivingAddress
from botcore.models import TelegramBot
from botcore.tron.persistence import reserve_sqlite_write


class AddressConflict(ValueError):
    """保存时机器人身份或收款配置已发生变化。"""


def current_address(bot: TelegramBot, *, lock: bool = False) -> ShopReceivingAddress | None:
    addresses = ShopReceivingAddress.objects.filter(bot=bot, telegram_bot_id=bot.telegram_id)
    if lock:
        addresses = addresses.select_for_update()
    return addresses.first()


@transaction.atomic
def save_address(
    *, bot_id: int, operator_id: int, telegram_bot_id: str, address: str, enabled: bool,
    previous_address: str, previous_enabled: bool,
) -> ShopReceivingAddress:
    reserve_sqlite_write(ShopReceivingAddress.objects.filter(pk__isnull=True), "enabled")
    if not get_user_model().objects.select_for_update().filter(
        pk=operator_id, is_active=True, is_superuser=True, is_staff=True,
    ).exists():
        raise PermissionDenied("当前账号无权配置收款地址。")
    bot = TelegramBot.objects.select_for_update().get(pk=bot_id)
    if not bot.telegram_id or bot.telegram_id <= 0 or str(bot.telegram_id) != telegram_bot_id:
        raise AddressConflict("机器人身份已变化或尚未确认，请刷新后重试。")
    current = current_address(bot, lock=True)
    # 未收到响应时重试同一请求，保留已经生效的配置和首次操作记录。
    if current and (current.address, current.enabled) == (address, enabled):
        return current
    observed = (current.address, current.enabled) if current else ("", False)
    if observed != (previous_address, previous_enabled):
        raise AddressConflict("收款地址配置已更新，请刷新后重新核对。")
    config = current or ShopReceivingAddress(bot=bot, telegram_bot_id=bot.telegram_id)
    config.address = address
    config.enabled = enabled
    config.clean()
    config.save()
    LogEntry.objects.log_actions(
        user_id=operator_id, queryset=[config], action_flag=CHANGE if current else ADDITION,
        change_message="在充值管理中保存商城收款配置。",
    )
    return config
