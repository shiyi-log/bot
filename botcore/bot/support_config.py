"""读取绑定到当前 Telegram 机器人身份的私聊客服名单。"""

from dataclasses import dataclass

from botcore.bot.transport import MAX_TELEGRAM_IDENTIFIER, is_valid_update_id
from botcore.models import BotSupportSettings


@dataclass(frozen=True)
class SupportAdminAllowlist:
    stored: list[object]
    ids: tuple[int, ...]


def support_admin_allowlist(bot_id: int, telegram_bot_id: int) -> SupportAdminAllowlist | None:
    """同时读取有效管理员和用于投递前比对的原始名单。"""
    if not is_valid_update_id(telegram_bot_id):
        return None
    raw = BotSupportSettings.objects.filter(
        bot_id=bot_id, bot__enabled=True, telegram_bot_id=telegram_bot_id,
    ).values_list("admin_chat_ids", flat=True).first()
    if not isinstance(raw, list):
        return None
    ids = dict.fromkeys(
        int(value)
        for value in raw
        if isinstance(value, str) and 0 < len(value) <= 19 and value.isascii() and value.isdecimal()
    )
    return SupportAdminAllowlist(
        stored=raw,
        ids=tuple(value for value in ids if 0 < value <= MAX_TELEGRAM_IDENTIFIER),
    )


def support_admin_ids(bot_id: int, telegram_bot_id: int) -> tuple[int, ...]:
    """停用或更换机器人身份后，旧名单不再授权转发和回复。"""
    allowlist = support_admin_allowlist(bot_id, telegram_bot_id)
    return allowlist.ids if allowlist is not None else ()
