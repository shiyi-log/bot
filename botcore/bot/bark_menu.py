"""在机器人私聊中管理用户自己的 Bark 绑定。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from botcore.bot.id_query import is_id_share
from botcore.bot.transport import is_valid_update_id
from botcore.models import BarkSetupDraft, TelegramBot, TelegramUser
from botcore.modules import module_enabled
from botcore.services.bark import parse_device_key
from botcore.services.bark_bindings import PRIVATE_TOGGLES, perform_bark_action
from botcore.services.bark_content import CONTENT_ACTIONS, CONTENT_MODES

if TYPE_CHECKING:
    from collections.abc import Callable

    from botcore.bot.updates import MessageUpdate, Reply
    from botcore.services.bark_bindings import BarkState


BARK_HELP = "点击「设置设备密钥」，然后直接发送 Bark 设备密钥或官方推送链接。也可发送 /bark <设备密钥>。"
BARK_SETUP_PROMPT = "请直接发送 Bark 设备密钥或官方推送链接。\n发送 /cancel 取消设置。"
BARK_PRIVATE = "请在机器人私聊中设置 Bark，勿在群里发送设备密钥。"
_BARK_CALLBACK = re.compile(
    r"bark:(status|setup|test|pause|resume_ask|resume|private_on|private_off|ask|unbind|"
    + "|".join(sorted(CONTENT_ACTIONS)) + r"):([a-f0-9]{32}):([a-f0-9]{14})",
)
_BARK_INPUT = re.compile(r"api\.day\.app|(?:^|\s)/bark", re.IGNORECASE)
BARK_DRAFT_MINUTES = 10

_CONTENT_LABELS = {mode: mode.label for mode in CONTENT_MODES}
_CONTENT_DESCRIPTIONS = {
    "private": "仅提示收到新私聊和时间，隐藏发送者与正文。",
    "summary": "包含发送者显示名、时间和消息类型，不含正文。",
    "full": "包含发送者显示名、时间、消息类型及最多 1000 字的正文或媒体说明，不发送附件。",
}


def contains_bark_input(message: dict[str, Any]) -> bool:
    """避免误粘贴、转发和隐藏链接进入客服复制、回复草稿或地址备注。"""
    values = [message.get("text"), message.get("caption")]
    for key in ("entities", "caption_entities"):
        entities = message.get(key)
        if isinstance(entities, list):
            values.extend(item.get("url") for item in entities if isinstance(item, dict))
    return any(isinstance(value, str) and _BARK_INPUT.search(value) for value in values)


@dataclass(frozen=True)
class BarkCallback:
    action: str
    version: str
    signature: str


def parse_bark_callback(data: str) -> BarkCallback | None:
    match = _BARK_CALLBACK.fullmatch(data)
    return BarkCallback(*match.groups()) if match else None


def _signature(bot_id: int, telegram_bot_id: int, user_id: int, action: str, version: str) -> str:
    # 最长操作 private_off 刚好占满 Telegram 的 64 字节回调上限。
    value = f"{bot_id}:{telegram_bot_id}:{user_id}:{action}:{version}"
    return salted_hmac("botcore.bark.callback", value, algorithm="sha256").hexdigest()[:14]


def _content_status(state: BarkState) -> str:
    text = f"推送内容：{_CONTENT_LABELS[state.content_mode]} · {_CONTENT_DESCRIPTIONS[state.content_mode]}"
    if state.content_pending:
        text += f"\n后台申请切换到「{_CONTENT_LABELS[state.content_pending]}」，待本人确认。"
    return text


def _content_menu(
    user_id: int, state: BarkState, action: str, key: Callable[[str, str], dict[str, str]],
) -> Reply:
    lines = ["🔔 Bark 私聊推送内容", _content_status(state)]
    if state.message:
        lines.append(state.message)
    if action == "content":
        lines.extend(
            f"{label} · {_CONTENT_DESCRIPTIONS[mode]}"
            for mode, label in _CONTENT_LABELS.items() if mode != state.content_mode
        )
        lines.append("选择隐私立即生效。摘要和正文可先预览，确认后才会发送到 Bark 官方服务。")
        rows = [[key(label, f"c_{mode}") for mode, label in _CONTENT_LABELS.items()]]
        if state.content_pending:
            lines.append(f"点击「{_CONTENT_LABELS[state.content_pending]}」查看后台申请的预览，或拒绝此次变更。")
            rows.append([key("拒绝后台变更", "c_cancel")])
        rows.append([key("返回 Bark 通知", "status")])
    else:
        mode = action.removeprefix("c_")
        label = _CONTENT_LABELS[mode]
        example = "14:30 · 小林 · 文字消息" + (" · 明天上午见。" if mode == "full" else "")
        lines.extend([
            f"{label}预览（示例）\n{example}",
            f"确认后，新私聊提醒会通过 Bark 官方服务推送。{_CONTENT_DESCRIPTIONS[mode]}",
        ])
        if mode == "full":
            lines.append("遇到受保护的消息或识别出疑似验证码时，仅提示收到消息的时间。")
        rows = [[key(f"确认使用{label}", f"ok_{mode}")], [key("返回选择", "content")]]
    lines.append("更改内容不会自动开启私聊提醒，也不影响地址监控。")
    return {"chat_id": user_id, "text": "\n\n".join(lines), "reply_markup": {"inline_keyboard": rows}}


def bark_reply(
    bot: TelegramBot, telegram_bot_id: int, user_id: int,
    *, value: str = "", callback: BarkCallback | None = None,
    setup_draft: BarkSetupDraft | None = None,
) -> Reply:
    reply: Reply = {"chat_id": user_id, "text": "", "reply_markup": None}
    if not is_valid_update_id(telegram_bot_id):
        reply["text"] = "机器人身份尚未确认，请稍后重试。"
        return reply
    action = "bind" if value else "status"
    version = ""
    if callback:
        version = callback.version
        signature = _signature(bot.pk, telegram_bot_id, user_id, callback.action, version)
        if not constant_time_compare(signature, callback.signature):
            reply["text"] = "此按钮已失效，请发送 /bark 重新打开。"
            return reply
        action = callback.action

    if action == "setup":
        # 与普通私聊、重开菜单和取消操作按同一用户串行，拿到锁后再校验按钮。
        user = TelegramUser.objects.select_for_update().filter(
            telegram_id=user_id, is_active=True, is_bot=False,
        ).first()
        now = timezone.now()
        draft = BarkSetupDraft.objects.filter(
            bot=bot, telegram_bot_id=telegram_bot_id, user=user,
            revision=version, expires_at__gt=now,
        ).first()
        if draft is None:
            reply["text"] = "此按钮已失效，请重新打开 Bark 通知。"
            return reply
        if not draft.activated:
            draft.activated = True
            draft.expires_at = now + timedelta(minutes=BARK_DRAFT_MINUTES)
            draft.save(update_fields=["activated", "expires_at"])
        reply["text"] = BARK_SETUP_PROMPT
        return reply

    if action == "private_on" and not module_enabled("accounts"):
        reply["text"] = "Telegram 个人账号已停用，无法开启私聊提醒。"
        return reply
    state = perform_bark_action(
        bot=bot, telegram_bot_id=telegram_bot_id, telegram_user_id=user_id,
        action="status" if action in ("ask", "resume_ask") else action, value=value, expected_version=version,
    )
    if action in CONTENT_ACTIONS and not state.bound:
        reply["text"] = state.message or "此按钮已失效，请发送 /bark 重新打开。"
        return reply

    def key(label: str, operation: str) -> dict[str, str]:
        # 开关都绑定当前监听周期和内容范围，旧菜单不能撤销新授权或清空新预览。
        uses_content = operation in CONTENT_ACTIONS or operation in PRIVATE_TOGGLES
        revision = state.content_revision if uses_content else state.version
        signature = _signature(bot.pk, telegram_bot_id, user_id, operation, revision)
        return {"text": label, "callback_data": f"bark:{operation}:{revision}:{signature}"}

    # 过期预览不能用新版本重新签出确认按钮。
    if action in ("content", "c_summary", "c_full") and version == state.content_revision:
        return _content_menu(user_id, state, action, key)
    if setup_draft is not None:
        if state.bound:
            setup_draft.delete()
        else:
            setup_draft.activated = False
            setup_draft.save(update_fields=["activated"])
    lines = ["🔔 Bark 通知"]
    if state.message:
        lines.append(state.message)
    if not state.bound:
        lines.extend(["设备状态：未绑定", BARK_HELP])
    else:
        lines.append("设备状态：已开启" if state.enabled else "设备状态：已暂停全部 Bark 通知")
        lines.append(f"设备密钥：{state.masked_key or '无法识别，请重新绑定'}")
        if not state.private_enabled:
            private_status = "已关闭"
        elif not state.enabled:
            private_status = "已随设备暂停"
        elif not state.private_available or not module_enabled("accounts"):
            private_status = "已暂停，请检查账号登录状态和通知设置"
        else:
            private_status = "已开启"
        lines.append(f"私聊提醒：{private_status}")
        lines.append(_content_status(state))
        lines.append("更换设备请重新发送 /bark 新设备密钥。")
    lines.append("启用后，地址监控提醒正文和已授权的私聊提醒内容会发送到 Bark 官方服务。")
    if not state.bound:
        if not state.message:
            user = TelegramUser.objects.filter(telegram_id=user_id, is_active=True, is_bot=False).first()
            if user is not None:
                draft, _ = BarkSetupDraft.objects.update_or_create(
                    bot=bot, telegram_bot_id=telegram_bot_id, user=user,
                    defaults={
                        "revision": uuid4(),
                        "activated": False,
                        "expires_at": timezone.now() + timedelta(minutes=BARK_DRAFT_MINUTES),
                    },
                )
                signature = _signature(bot.pk, telegram_bot_id, user_id, "setup", draft.revision.hex)
                reply["reply_markup"] = {"inline_keyboard": [[{
                    "text": "设置设备密钥",
                    "callback_data": f"bark:setup:{draft.revision.hex}:{signature}",
                }]]}
        reply["text"] = "\n\n".join(lines)
        return reply

    reply["text"] = "\n\n".join(lines)

    if action == "resume_ask" and state.version == version and not state.enabled and state.masked_key:
        reply["text"] = (
            f"请核对 Bark 设备密钥：{state.masked_key}\n\n"
            "后台设置或更换的设备需要本人确认。恢复后，已订阅的监控提醒会发往此设备。"
            "如果你不认识该设备，请取消并重新绑定自己的密钥。"
        )
        rows = [[key("确认恢复", "resume"), key("取消", "status")]]
    elif action == "ask" and state.version == version:
        reply["text"] = "确认解绑当前 Bark 设备？解绑后将停止 Bark 通知，Telegram 地址监控不受影响。"
        rows = [[key("确认解绑", "unbind"), key("取消", "status")]]
    else:
        if state.enabled:
            rows = [[key("测试推送", "test"), key("暂停通知", "pause")]]
        else:
            rows = [[key("恢复通知", "resume_ask")]] if state.masked_key else []
        if state.private_enabled:
            rows.append([key("关闭私聊提醒", "private_off")])
        elif state.enabled and module_enabled("accounts"):
            rows.append([key("开启私聊提醒", "private_on")])
        if state.content_revision:
            rows.append([key("推送内容", "content")])
        rows.append([key("解绑设备", "ask")])
    reply["reply_markup"] = {"inline_keyboard": rows}
    return reply


def bark_command_reply(message: MessageUpdate, bot: TelegramBot, telegram_bot_id: int) -> Reply:
    user_id = message.private_user_id
    if user_id is None:
        return {"chat_id": message.chat_id, "text": BARK_PRIVATE, "reply_markup": None}
    parts = message.text.split(maxsplit=1)
    if len(parts) == 2:
        BarkSetupDraft.objects.filter(bot=bot, telegram_bot_id=telegram_bot_id, user__telegram_id=user_id).delete()
    return bark_reply(bot, telegram_bot_id, user_id, value=parts[1] if len(parts) == 2 else "")


def bark_setup_input_reply(message: MessageUpdate, bot: TelegramBot, telegram_bot_id: int) -> Reply | None:
    """仅消费本人直接输入的文本，避免延迟或转发的密钥落入客服。"""
    user_id = message.private_user_id
    value = message.text or message.message.get("caption")
    if user_id is None or message.command or not isinstance(value, str) or not value.strip():
        return None
    # _record_update 已在回执事务中锁定用户，按相同顺序锁定草稿直到绑定或失活。
    draft = BarkSetupDraft.objects.select_for_update().filter(
        bot=bot, telegram_bot_id=telegram_bot_id, user__telegram_id=user_id,
    ).first()
    if draft is None:
        return None
    expired = draft.expires_at <= timezone.now()
    if expired:
        draft.delete()
    if not draft.activated:
        return None

    # 非直接输入只拦截符合密钥格式的内容，普通媒体和转发仍走原有流程。
    if expired or not message.text or is_id_share(message.message):
        try:
            parse_device_key(value)
        except ValueError:
            return None
        prompt = "Bark 设置窗口已过期。请发送 /bark 重新打开设置。" if expired else BARK_SETUP_PROMPT
        return {"chat_id": user_id, "text": prompt, "reply_markup": None}
    if not module_enabled("bark"):
        draft.delete()
        return {"chat_id": user_id, "text": "Bark 通知已停用。", "reply_markup": None}
    return bark_reply(bot, telegram_bot_id, user_id, value=message.text, setup_draft=draft)
