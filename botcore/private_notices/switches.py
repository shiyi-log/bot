"""按当前机器人和本人保存提醒类别，暂停与恢复都不改变原始订阅。"""

from __future__ import annotations

import re
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import uuid4

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.http import urlsafe_base64_encode

from botcore.bot.transport import is_valid_update_id
from botcore.models import TelegramBot
from botcore.modules import module_enabled
from botcore.private_notices.models import NoticePreference, PrivateConnection
from botcore.private_notices.preferences import cancel_pending

if TYPE_CHECKING:
    from botcore.bot.updates import Reply


# 回调使用固定短码，新增项不改变旧按钮的含义。
_ITEMS = {
    "tx": ("transfer", "TRX / USDT 转账"),
    "tr": ("trc10", "TRC10 转账"),
    "rs": ("resource", "能量与带宽"),
    "au": ("authorization", "合约授权与取消"),
    "pm": ("permission", "账户权限变更"),
    "uf": ("usdt_freeze", "USDT 冻结预警与结果"),
    "in": ("private", "私聊第三方提醒"),
}
_CALLBACK = re.compile(r"ns:([a-z]{2}):([01]):([a-f0-9]{32}):([A-Za-z0-9_-]{16})")


def load_rules(bot_id: int, telegram_bot_id: int, owner_id: int) -> dict[str, str]:
    return NoticePreference.objects.filter(
        bot_id=bot_id, telegram_bot_id=telegram_bot_id, owner_id=owner_id,
    ).values_list("rules", flat=True).first() or {}


def allows(rules: dict[str, str], category: str, observed_at: datetime) -> bool:
    """重开后只接收新事件，不能补发曾被关闭的旧提醒。"""
    if category not in rules:
        return True
    since = rules[category]
    if since == "off":
        return False
    try:
        return observed_at > datetime.fromisoformat(since)
    except (ValueError, TypeError):
        return False


def is_allowed(*, bot_id: int, telegram_bot_id: int, owner_id: int, category: str, observed_at: datetime) -> bool:
    return allows(load_rules(bot_id, telegram_bot_id, owner_id), category, observed_at)


def _signature(settings: NoticePreference, payload: str) -> str:
    owner = f"{settings.bot_id}:{settings.telegram_bot_id}:{settings.owner_id}"
    digest = salted_hmac("botcore.notice-switch", f"{owner}:{payload}", algorithm="sha256").digest()
    return urlsafe_base64_encode(digest[:12])


def _category_enabled(category: str) -> bool:
    if category == "private":
        return module_enabled("private_notices") or module_enabled("accounts", "bark")
    return module_enabled("tron")


def _change(settings: NoticePreference, data: str) -> str:
    match = _CALLBACK.fullmatch(data)
    if not match or match[3] != settings.revision.hex or not constant_time_compare(
        _signature(settings, data.rsplit(":", 1)[0]), match[4],
    ):
        return "按钮已失效，请使用下方最新设置。"
    if match[1] not in _ITEMS:
        return "按钮已失效，请重新打开通知管理。"
    category, label = _ITEMS[match[1]]
    if not _category_enabled(category):
        return "此功能已停用。"
    enabled = match[2] == "1"
    if category == "private":
        connection = PrivateConnection.objects.select_for_update().filter(
            bot_id=settings.bot_id, telegram_bot_id=settings.telegram_bot_id, owner_id=settings.owner_id,
        ).first()
        if connection:
            cancel_pending(connection.channels.all())
    settings.rules[category] = timezone.now().isoformat() if enabled else "off"
    settings.revision = uuid4()
    settings.save(update_fields=["rules", "revision"])
    return f"已{'开启' if enabled else '关闭'}「{label}」。"


@transaction.atomic
def switches_reply(bot: TelegramBot, telegram_bot_id: int, user_id: int, data: str = "") -> Reply:
    reply: Reply = {"chat_id": user_id, "text": "", "reply_markup": None}
    if not is_valid_update_id(user_id) or not is_valid_update_id(telegram_bot_id) or not TelegramBot.objects.filter(
        pk=bot.pk, enabled=True, telegram_id=telegram_bot_id,
    ).exists():
        reply["text"] = "机器人身份尚未确认，请重新打开 /notifications。"
        return reply
    if data == "ns:channels":
        if not module_enabled("private_notices"):
            reply["text"] = "私聊通知已停用。"
            return reply
        from botcore.private_notices.menu import channel_home

        return channel_home(bot, telegram_bot_id, user_id)
    settings, _ = NoticePreference.objects.select_for_update().get_or_create(
        bot=bot, telegram_bot_id=telegram_bot_id, owner_id=user_id,
    )
    note = _change(settings, data) if data else ""
    rows = []
    for key, (category, label) in _ITEMS.items():
        if not _category_enabled(category):
            continue
        active = settings.rules.get(category) != "off"
        payload = f"ns:{key}:{int(not active)}:{settings.revision.hex}"
        rows.append([{
            "text": f"{'✅' if active else '🔕'} {label} · {'点击关闭' if active else '点击开启'}",
            "callback_data": f"{payload}:{_signature(settings, payload)}",
        }])
    if module_enabled("private_notices"):
        rows.append([{"text": "设置私聊通知渠道", "callback_data": "ns:channels"}])
    if not rows:
        reply["text"] = "当前没有可用的通知类别。"
        return reply
    reply["text"] = "\n\n".join(filter(None, (
        "🔔 通知管理", note,
        "✅ 已允许　🔕 已关闭\n点击对应按钮即可单独开关。设置只影响本人在此机器人的提醒。",
        "地址提醒沿用原有监听范围和阈值，重新开启不补发旧消息。" if module_enabled("tron") else "",
        "USDT 冻结提醒适用于已开启转账或资源监听的地址，不受金额和资源阈值限制。" if module_enabled("tron") else "",
        "私聊提醒可任选一种方式开启，避免重复通知。" if module_enabled("accounts", "bark", "private_notices") else "",
        "后台已登录的 Telegram 账号请用 /bark 开启私聊提醒。" if module_enabled("accounts", "bark") else "",
        "使用秘书模式请用 /notify 授权并选择渠道。" if module_enabled("private_notices") else "",
    )))
    reply["reply_markup"] = {"inline_keyboard": rows}
    return reply
