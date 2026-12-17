"""授权账号的渠道设置与待发通知清理。"""

import re
from datetime import timedelta
from uuid import uuid4

from django.db import transaction
from django.utils import timezone

from botcore.bot.transport import is_valid_update_id
from botcore.crypto import decrypt_text, encrypt_text
from botcore.models import TelegramBot
from botcore.private_notices.models import NoticeChannel, PrivateConnection, PrivateDelivery
from botcore.private_notices.providers import network_enabled, normalize_target


def clear_preferences(connection: PrivateConnection) -> None:
    """连接已锁定。解绑时连同已授权目标、待发内容及历史一起清除。"""
    connection.channels.all().delete()
    connection.include_words = connection.exclude_words = ""
    connection.quiet_start = connection.quiet_end = None


def cancel_pending(routes, *, include_tests: bool = True) -> None:
    pending = PrivateDelivery.objects.filter(route__in=routes, status="pending")
    if not include_tests:
        pending = pending.filter(is_test=False)
    pending.update(
        status="cancelled", finished_at=timezone.now(), body="", error_code="preferences_changed",
        lease_id=None, lease_until=None,
    )


def _set_filter(connection: PrivateConnection, action: str, value: str) -> str:
    if action == "quiet":
        if value == "off":
            connection.quiet_start = connection.quiet_end = None
        else:
            times = re.fullmatch(r"([01]?\d|2[0-3])-([01]?\d|2[0-3])", value, re.ASCII)
            if not times or int(times[1]) == int(times[2]):
                raise ValueError("请输入两个不同的整点，例如 /notify quiet 22-8，关闭请用 off。")
            connection.quiet_start, connection.quiet_end = map(int, times.groups())
    else:
        words = value.split()
        if not 1 <= len(words) <= 10 or any(len(word) > 32 for word in words):
            raise ValueError("请用空格分隔 1 至 10 个关键词，每词最多 32 字，清除请用 off。")
        # 固定前缀避免用户输入被加密助手当成已加密的值。
        encoded = "" if value == "off" else encrypt_text(" " + " ".join(words))
        setattr(connection, f"{action}_words", encoded)
    cancel_pending(connection.channels.all())
    return "筛选规则已更新，此前排队的通知已取消。"


def _bind(connection: PrivateConnection, channel: str, value: str) -> str:
    target = normalize_target(channel, value)
    route = connection.channels.filter(channel=channel).first()
    if route and decrypt_text(route.target) == target:
        return "该目标已绑定，当前设置未变。请删除含密钥或别名的命令。"
    if route:
        route.delete()
    connection.channels.create(channel=channel, target=encrypt_text(target))
    return "已绑定，请删除含密钥或别名的命令，选择下方通知模式后才会推送。"


def _change_channel(route: NoticeChannel, action: str, value: str) -> str:
    if action == "remove":
        route.delete()
        return "已移除该渠道和相关记录。"
    if action == "test":
        if route.deliveries.filter(is_test=True, created_at__gt=timezone.now() - timedelta(seconds=30)).exists():
            raise ValueError("请间隔 30 秒再测试。")
        route.deliveries.create(
            revision=route.revision, is_test=True, body=encrypt_text("这是一条测试通知，未包含任何私聊内容。"),
        )
        return "测试通知已加入队列，可在通知记录查看结果。"
    if action == "enable" and value in NoticeChannel.Mode.values:
        route.mode = value
        route.enabled = True
        route.enabled_at = timezone.now()
    elif action == "pause":
        route.enabled = False
        route.enabled_at = None
    else:
        raise ValueError("请重新打开 /notify。")
    cancel_pending(NoticeChannel.objects.filter(pk=route.pk))
    route.revision = uuid4()
    route.save(update_fields=["enabled", "enabled_at", "mode", "revision"])
    return "已按所选模式开启通知。" if route.enabled else "已暂停该渠道。"


@transaction.atomic
def configure(
    *, bot: TelegramBot, telegram_bot_id: int, user_id: int, action: str = "status",
    channel: str = "", value: str = "", expected_revision: str = "",
) -> tuple[PrivateConnection | None, str]:
    if not is_valid_update_id(user_id) or not is_valid_update_id(telegram_bot_id) or not TelegramBot.objects.filter(
        pk=bot.pk, telegram_id=telegram_bot_id, enabled=True,
    ).exists():
        return None, "机器人身份尚未确认，请稍后重试。"
    connection = PrivateConnection.objects.select_for_update().filter(
        bot=bot, telegram_bot_id=telegram_bot_id, owner_id=user_id, active=True,
    ).first()
    if connection is None:
        return None, "尚未连接，请先在 Telegram 授权此机器人访问指定私聊。"
    if (expected_revision or action in {"enable", "pause", "test", "remove", "clear"}) and (
        expected_revision != connection.revision.hex
    ):
        return connection, "此菜单已失效，请重新打开 /notify。"
    if action == "status":
        return connection, ""
    if action in {"bind", "enable", "test"} and not network_enabled(channel):
        return connection, "服务端尚未启用该通知渠道。"
    try:
        if action == "clear":
            clear_preferences(connection)
            feedback = "已清除所有通知渠道、规则和记录。可在 Telegram 中断开机器人连接。"
        elif action in {"include", "exclude", "quiet"}:
            feedback = _set_filter(connection, action, value)
        elif action == "bind":
            feedback = _bind(connection, channel, value)
        else:
            route = connection.channels.filter(channel=channel).first()
            if not route:
                return connection, "请先绑定渠道。"
            feedback = _change_channel(route, action, value)
    except ValueError as exc:
        return connection, str(exc)
    if action != "test":
        connection.revision = uuid4()
        connection.save(update_fields=["revision", "include_words", "exclude_words", "quiet_start", "quiet_end"])
    return connection, feedback
