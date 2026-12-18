"""私聊通知菜单只使用渠道名称和状态，密钥、别名和筛选词不进入回执。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.http import urlsafe_base64_encode

from botcore.bot.id_query import is_id_share
from botcore.bot.transport import is_valid_update_id
from botcore.modules import module_enabled
from botcore.private_notices.models import NoticeChannel, PrivateConnection, PrivateDelivery
from botcore.private_notices.preferences import configure
from botcore.private_notices.providers import network_enabled
from botcore.private_notices.switches import load_rules

if TYPE_CHECKING:
    from botcore.bot.updates import Reply
    from botcore.middleware.base import MessageContext
    from botcore.models import TelegramBot


CHANNELS = dict(NoticeChannel.Channel.choices)
MODES = dict(NoticeChannel.Mode.choices)
DISCLOSURES = {
    "private": "只发送「Telegram 有新私信」，不含发件人和消息正文。",
    "summary": "发送发件人显示名、北京时间和消息类型，不含正文。",
    "full": "发送发件人显示名、北京时间、消息类型及最多 1000 字的正文或媒体说明，不发送附件。",
}
STATUS = dict(PrivateDelivery.Status.choices)
CONNECT = (
    "请先在 Telegram 设置的「聊天自动化」（Chat Automation）中连接本机器人，"
    "选择允许访问的私聊。无需提供登录验证码或密码。连接后发送 /notify。"
    "\n\n发送 /notifications 可打开通知管理。"
)
EXPIRED = "此按钮已失效，请重新发送 /notify。"
_CALLBACK = re.compile(r"pn:([a-z]{1,9}):([bpew-]):([a-f0-9]{32}):([a-zA-Z0-9_-]{16})")


def _signature(bot_id: int, telegram_bot_id: int, user_id: int, payload: str) -> str:
    # 12 字节签名编码成 16 个字符，最长的确认按钮恰好占 64 字节。
    value = f"{bot_id}:{telegram_bot_id}:{user_id}:{payload}"
    digest = salted_hmac("botcore.private-notices", value, algorithm="sha256").digest()
    return urlsafe_base64_encode(digest[:12])


def _state(route: NoticeChannel | None) -> str:
    if route is None:
        return "未绑定"
    return MODES[route.mode] if route.enabled else "未开启"


def _history(connection: PrivateConnection) -> str:
    recent = PrivateDelivery.objects.filter(route__connection=connection).order_by("-created_at", "-pk")
    lines = ["最近通知 · 北京时间"]
    for date, channel, test, status in recent.values_list("created_at", "route__channel", "is_test", "status")[:8]:
        label = "测试" if test else "私信"
        moment = timezone.localtime(date).strftime("%m-%d %H:%M")
        lines.append(f"{moment}　{CHANNELS[channel]} {label} · {STATUS[status]}")
    return "\n".join(lines) if len(lines) > 1 else "暂无通知记录。"


def _rules(connection: PrivateConnection) -> str:
    include = "已设" if connection.include_words else "未设"
    exclude = "已设" if connection.exclude_words else "未设"
    quiet = "关闭"
    if connection.quiet_start is not None:
        quiet = f"{connection.quiet_start:02}:00 至 {connection.quiet_end:02}:00"
    return (
        f"所有渠道共用以下设置\n包含词 {include} · 排除词 {exclude}\n免打扰（北京时间）{quiet}\n\n"
        "排除词优先。设置包含词后，仅提醒命中任一包含词的消息。免打扰期间的来信不补发。\n\n"
        "发送命令可替换对应规则，每组最多 10 个词，每词最多 32 字，以空格分隔。\n"
        "/notify include 订单 紧急\n/notify exclude 广告\n/notify quiet 22-8\n\n"
        "把参数改成 off 可清除该项，例如 /notify quiet off。"
        "请在 Telegram 的「聊天自动化」中调整联系人范围。"
    )


def _render(
    user_id: int, connection: PrivateConnection | None, note: str, *, page: str = "home", channel: str = "",
) -> Reply:
    reply: Reply = {"chat_id": user_id, "text": "", "reply_markup": None}
    if connection is None or not connection.active:
        reply["text"] = "\n\n".join(filter(None, (note, CONNECT)))
        return reply

    def button(label: str, action: str, target: str = "") -> dict[str, str]:
        payload = f"pn:{action}:{target[:1] or '-'}:{connection.revision.hex}"
        signature = _signature(connection.bot_id, connection.telegram_bot_id, user_id, payload)
        return {"text": label, "callback_data": f"{payload}:{signature}"}

    channels = connection.channels.only("connection", "channel", "mode", "enabled")
    rows = []
    if page == "records":
        text = _history(connection)
    elif page == "rules":
        text = _rules(connection)
    elif page == "askclear":
        text = "确认删除全部渠道、筛选规则和通知记录？如需断开机器人，请在 Telegram 的「聊天自动化」中解除连接。"
        rows.append([button("确认清除全部", "clear")])
    elif page == "askdrop":
        text = f"确认解绑 {CHANNELS[channel]}？该渠道将停止接收新通知，已有记录会一并删除。"
        rows.append([button("确认解绑", "remove", channel), button("取消", "show", channel)])
    elif page in MODES:
        text = (
            f"向 {CHANNELS[channel]} 发送{MODES[page]}提醒\n\n{DISCLOSURES[page]}\n\n"
            "请先测试并核实接收方。通知内容加密排队，投递时限 1 小时。投递结束满 7 天后由后台清理记录。"
            "第三方按其政策处理收到的数据。可用 /notify 暂停或解绑，已发出的请求无法撤回。"
        )
        rows.append([button(f"同意并开启{MODES[page]}提醒", f"ok{page}", channel)])
        rows.append([button("取消", "show", channel)])
    elif channel:
        route = channels.filter(channel=channel).first()
        name = CHANNELS[channel]
        text = f"{name} · {_state(route)}"
        if network_enabled(channel):
            target = "绑定码" if channel in {"webhook", "email"} else "推送密钥"
            text += f"\n\n绑定或更换请发送\n/notify bind {channel} {target}\n请勿单独发送{target}。"
            if channel in {"webhook", "email"}:
                text += "请向管理员索取对应预设目标的专用绑定码，勿发送邮箱地址或网址。"
            elif channel == "pushplus":
                text += "请使用独立的 PushPlus 令牌并检查该平台的转发规则。"
            if route:
                text += "\n\n更换目标会清除该渠道的记录并停止通知。请先测试，核实接收方后选择提醒内容。"
                text += "隐私模式只提示有新消息。"
                rows.append([button("发送测试通知", "test", channel)])
                rows.append([button(label, mode, channel) for mode, label in MODES.items()])
        else:
            text += "\n\n服务端尚未启用该通知渠道。"
        if route:
            if route.enabled:
                rows.append([button("暂停通知", "pause", channel)])
            rows.append([button("解绑渠道", "askdrop", channel)])
    else:
        text = (
            "🔔 私聊通知 · 已连接\n\n仅提醒所选私聊中的新来信。每个渠道可绑定一个目标，"
            "需要单独同意才会发送。点击渠道设置或暂停通知。\n\n发送 /notifications 可打开通知管理。"
        )
        routes = {route.channel: route for route in channels}
        entries = [
            button(f"{name} · {_state(routes.get(key))}", "show", key) for key, name in CHANNELS.items()
            if key != NoticeChannel.Channel.BARK or module_enabled("bark")
        ]
        rows = [entries[:2], entries[2:], [button("关键词与免打扰", "rules"), button("通知记录", "records")]]
        rows.append([button("清除私聊通知设置", "askclear")])
    if page != "home" or channel:
        rows.append([button("返回私聊通知", "home")])
    if page == "home" or channel:
        if load_rules(connection.bot_id, connection.telegram_bot_id, connection.owner_id).get("private") == "off":
            text += "\n\n私聊总开关已关闭，请在 /notifications 中开启私聊提醒。"
        elif not network_enabled() and not channel:
            text += "\n\n服务端尚未启用第三方通知。"
    reply["text"] = "\n\n".join(filter(None, (note, text)))
    reply["reply_markup"] = {"inline_keyboard": rows}
    return reply


def channel_home(bot: TelegramBot, telegram_bot_id: int, user_id: int) -> Reply:
    connection, note = configure(bot=bot, telegram_bot_id=telegram_bot_id, user_id=user_id)
    return _render(user_id, connection, note)


def command_reply(context: MessageContext) -> Reply:
    message = context.message
    user_id = message.private_user_id
    if user_id is None or is_id_share(message.message):
        return {"chat_id": message.chat_id, "text": "请本人在机器人私聊中发送 /notify，勿转发命令。", "reply_markup": None}
    if not context.receipt_id or not is_valid_update_id(context.telegram_bot_id):
        return {"chat_id": user_id, "text": "无法确认更新来源，请稍后重试。", "reply_markup": None}
    parts = message.text.split(maxsplit=2)
    if len(parts) == 1:
        return channel_home(context.bot, context.telegram_bot_id, user_id)
    action = parts[1].lower()
    value = parts[2] if len(parts) == 3 else ""
    channel = ""
    page = "home"
    if action == "bind":
        binding = value.split(maxsplit=1)
        if len(binding) != 2 or binding[0].lower() not in CHANNELS:
            return {"chat_id": user_id, "text": "请发送 /notify 选择渠道并查看绑定方法。", "reply_markup": None}
        channel, value = binding[0].lower(), binding[1]
        if channel == NoticeChannel.Channel.BARK and not module_enabled("bark"):
            return {"chat_id": user_id, "text": "Bark 通知已停用。请删除包含密钥的命令。", "reply_markup": None}
    elif action in {"include", "exclude", "quiet"}:
        page = "rules"
    else:
        return {"chat_id": user_id, "text": "请发送 /notify 查看可用操作。", "reply_markup": None}
    connection, note = configure(
        bot=context.bot, telegram_bot_id=context.telegram_bot_id, user_id=user_id,
        action=action, channel=channel, value=value,
    )
    return _render(user_id, connection, note, channel=channel, page=page)


def callback_reply(bot: TelegramBot, telegram_bot_id: int, user_id: int, data: str) -> Reply:
    match = _CALLBACK.fullmatch(data)
    if not match or not constant_time_compare(
        _signature(bot.pk, telegram_bot_id, user_id, data.rsplit(":", 1)[0]), match[4],
    ):
        return {"chat_id": user_id, "text": EXPIRED, "reply_markup": None}
    page, code, revision, _ = match.groups()
    channel = next((name for name in CHANNELS if name[0] == code), "")
    if channel == NoticeChannel.Channel.BARK and not module_enabled("bark"):
        return {"chat_id": user_id, "text": "Bark 通知已停用。", "reply_markup": None}
    action, value = "status", ""
    if page.startswith("ok") and page[2:] in MODES:
        action, value = "enable", page[2:]
    elif page in {"pause", "test", "remove", "clear"}:
        action = page
    connection, note = configure(
        bot=bot, telegram_bot_id=telegram_bot_id, user_id=user_id, action=action,
        channel=channel, value=value, expected_revision=revision,
    )
    if action in {"remove", "clear"} or (action == "status" and connection and connection.revision.hex != revision):
        page, channel = "home", ""
    return _render(user_id, connection, note, page=page, channel=channel)
