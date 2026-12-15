"""处理 Telegram 私聊中的 TRON 监听列表、输入和确认。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from unicodedata import category
from uuid import UUID, uuid4

from django.db.models import QuerySet
from django.utils import timezone

from botcore.bot.button_layout import private_module_entries
from botcore.bot.transport import is_valid_update_id
from botcore.models import (
    BotSettings,
    SupportReplyDraft,
    TelegramBotButton,
    TelegramUser,
    TronAddress,
    TronSubscription,
    TronSubscriptionDraft,
)
from botcore.tron.addresses import is_valid_tron_address

if TYPE_CHECKING:
    from botcore.bot.updates import MessageUpdate, Reply
    from botcore.models import TelegramBot


MAX_SUBSCRIPTIONS = 10
MAX_THRESHOLD = 2**63 - 1
MAX_REMARK_LENGTH = 80
DRAFT_DURATION = timedelta(minutes=10)
LISTEN_FIELDS = {"transfer": "transfer_started_at", "resource": "resource_started_at"}
KIND_LABELS = {"transfer": "转账监听", "resource": "资源监听"}
RESOURCE_SCOPE = "提醒范围包括能量和带宽变化、账户权限变动、TRC20 合约授权及取消授权、TRC10 代币转入和转出。"
METRICS = {
    "usdt": ("USDT 转账", "usdt_threshold_sun"),
    "trx": ("TRX 转账", "trx_threshold_sun"),
    "energy": ("能量变化", "energy_threshold"),
    "bandwidth": ("带宽变化", "bandwidth_threshold"),
}
STATUS_ACTIONS = {
    "pause_t": ("transfer", False),
    "resume_t": ("transfer", True),
    "pause_r": ("resource", False),
    "resume_r": ("resource", True),
}
SUBSCRIPTION_ACTIONS = {"manage", "metrics", "remark", "incoming", "both", "delete", *METRICS, *STATUS_ACTIONS}
# 沿用旧菜单的 mon。三个字节标记来源，最长的删除确认回调仍在 64 字节以内。
SUBSCRIPTION_PREFIXES = {
    TelegramBotButton.Module.TRON_MONITOR: "mon",
    TelegramBotButton.Module.TRON_TRANSFER: "mtx",
    TelegramBotButton.Module.TRON_RESOURCE: "mrs",
    TelegramBotButton.Module.TRON_ADDRESSES: "mad",
    TelegramBotButton.Module.TRON_THRESHOLD: "mth",
}
SUBSCRIPTION_MODULES = {prefix: module for module, prefix in SUBSCRIPTION_PREFIXES.items()}
SUBSCRIPTION_CALLBACK_PATTERN = re.compile(r"([a-z]{3}):([1-9][0-9]{0,18}):([a-z_]{1,9}):([0-9a-f]{1,32})")
SUBSCRIPTION_ID_PATTERN = re.compile(r"[1-9][0-9]{0,18}")
AMOUNT_PATTERN = re.compile(r"(?:[0-9]{1,19}(?:\.[0-9]{0,6})?|\.[0-9]{1,6})")
RESOURCE_PATTERN = re.compile(r"[0-9]{1,19}")
EXPIRED = "本次监听操作已失效，请重新打开地址监听菜单。"
UNKNOWN_ADDRESS = "这个地址不在你的监听列表中。"


@dataclass(frozen=True)
class SubscriptionCallback:
    """一个已验证格式的监听子菜单操作。"""

    button_id: int
    action: str
    module: str
    subscription_id: int | None = None
    nonce: UUID | None = None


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


def parse_subscription_callback(data: str) -> SubscriptionCallback | None:
    """识别 64 字节以内的操作回调和一次性确认标识。"""
    match = SUBSCRIPTION_CALLBACK_PATTERN.fullmatch(data)
    if match is None:
        return None
    prefix, source, action, argument = match.groups()
    module = SUBSCRIPTION_MODULES.get(prefix)
    if module is None:
        return None
    if module == TelegramBotButton.Module.TRON_THRESHOLD and action != "metrics" and action not in METRICS:
        return None
    button_id = int(source)
    if not is_valid_update_id(button_id):
        return None
    if action in {"confirm", "cancel"} and len(argument) == 32:
        return SubscriptionCallback(button_id, action, module, nonce=UUID(hex=argument))
    if action in SUBSCRIPTION_ACTIONS and SUBSCRIPTION_ID_PATTERN.fullmatch(argument):
        subscription_id = int(argument)
        if is_valid_update_id(subscription_id):
            return SubscriptionCallback(button_id, action, module, subscription_id=subscription_id)
    return None


def _reply(chat_id: int, text: str, rows: list[list[dict[str, str]]] | None = None) -> list[Reply]:
    return [{"chat_id": chat_id, "text": text, "reply_markup": {"inline_keyboard": rows} if rows else None}]


def _button(button: TelegramBotButton, text: str, action: str, argument: int | str) -> dict[str, str]:
    prefix = SUBSCRIPTION_PREFIXES[button.module]
    return {"text": text, "callback_data": f"{prefix}:{button.pk}:{action}:{argument}"}


def _draft(
    owner: SubscriptionOwner,
    button: TelegramBotButton,
    action: str,
    subscription: TronSubscription | None = None,
    metric: str = "",
) -> TronSubscriptionDraft:
    owner.clear_support_draft()
    draft, _ = TronSubscriptionDraft.objects.update_or_create(
        bot_id=owner.bot_id, telegram_bot_id=owner.telegram_bot_id, telegram_user_id=owner.chat_id,
        defaults={
            "button": button,
            "button_module": button.module,
            "action": action,
            "subscription": subscription,
            "metric": metric,
            "nonce": uuid4(),
            "expires_at": timezone.now() + DRAFT_DURATION,
        },
    )
    return draft


def _list_addresses(owner: SubscriptionOwner, button: TelegramBotButton, action: str) -> list[Reply]:
    subscriptions = list(owner.subscriptions().select_related("address").order_by("pk")[:MAX_SUBSCRIPTIONS])
    if not subscriptions:
        owner.drafts().delete()
        return _reply(owner.chat_id, "你还没有监听地址。")

    _draft(owner, button, action)
    next_action = "manage" if action == "addresses" else "metrics"
    rows = []
    for entry in subscriptions:
        address = entry.address.address
        label = f"{entry.remark[:24]} · {address[:8]}…{address[-6:]}" if entry.remark else address
        rows.append([_button(button, label, next_action, entry.pk)])
    prompt = "请输入要管理的地址。" if action == "addresses" else "请选择要设置阈值的地址。"
    return _reply(owner.chat_id, f"{prompt}\n可以点击下方地址，也可以直接输入 TRON 地址。", rows)


def _management_reply(owner: SubscriptionOwner, button: TelegramBotButton, entry: TronSubscription) -> list[Reply]:
    transfer_enabled = entry.transfer_started_at is not None
    resource_enabled = entry.resource_started_at is not None
    text = (
        f"地址管理\n{entry.address.address}\n"
        f"备注：{entry.remark or '未设置'}\n"
        f"转账监听：{'开启' if transfer_enabled else '暂停'}\n"
        f"转账方向：{'仅入账' if entry.incoming_only else '收入和支出'}\n"
        f"资源监听：{'开启' if resource_enabled else '暂停'}\n"
        f"{RESOURCE_SCOPE}\n暂停或恢复资源监听对以上各项同时生效。"
    )
    if not entry.address.enabled:
        text += "\n该地址已由管理员停用。"
    transfer = _button(button, "暂停转账监听", "pause_t", entry.pk) if transfer_enabled else _button(
        button, "恢复转账监听", "resume_t", entry.pk,
    )
    resource = _button(button, "暂停资源监听", "pause_r", entry.pk) if resource_enabled else _button(
        button, "恢复资源监听", "resume_r", entry.pk,
    )
    direction = _button(button, "提醒收入和支出", "both", entry.pk) if entry.incoming_only else _button(
        button, "仅提醒入账", "incoming", entry.pk,
    )
    return _reply(owner.chat_id, text, [
        [transfer, resource],
        [_button(button, "编辑备注", "remark", entry.pk), _button(button, "设置阈值", "metrics", entry.pk)],
        [direction],
        [_button(button, "删除监听地址", "delete", entry.pk)],
    ])


def _metrics_reply(owner: SubscriptionOwner, button: TelegramBotButton, entry: TronSubscription) -> list[Reply]:
    buttons = [_button(button, label, metric, entry.pk) for metric, (label, _) in METRICS.items()]
    return _reply(owner.chat_id, f"监听阈值设置\n{entry.address.address}\n请选择阈值类型。", [buttons[:2], buttons[2:]])


def _lock_subscription(owner: SubscriptionOwner, entry_id: int | None) -> TronSubscription | None:
    entries = owner.subscriptions().filter(pk=entry_id)
    address_id = entries.values_list("address_id", flat=True).first()
    if address_id is None:
        return None
    # 与后台启停及地址监控保持同一顺序，先锁地址再写订阅。
    address = TronAddress.objects.select_for_update().filter(pk=address_id).first()
    if address is None:
        return None
    entry = entries.select_for_update().filter(address=address).first()
    if entry is not None:
        entry.address = address
    return entry


def _change_status(
    owner: SubscriptionOwner, button: TelegramBotButton, entry: TronSubscription, action: str,
) -> list[Reply]:
    kind, active = STATUS_ACTIONS[action]
    field = LISTEN_FIELDS[kind]
    if active and not entry.address.enabled:
        return _reply(owner.chat_id, "该地址已由管理员停用，暂时无法恢复监听。")
    if active != (getattr(entry, field) is not None):
        setattr(entry, field, timezone.now() if active else None)
        entry.save(update_fields=[field])
    return _management_reply(owner, button, entry)


def _delete_prompt(owner: SubscriptionOwner, button: TelegramBotButton, entry: TronSubscription) -> list[Reply]:
    draft = _draft(owner, button, "delete", entry)
    text = f"确认删除地址 {entry.address.address} 的监听？转账和资源监听都会停止。"
    rows = [[
        _button(button, "确认删除", "confirm", draft.nonce.hex),
        _button(button, "取消", "cancel", draft.nonce.hex),
    ]]
    return _reply(owner.chat_id, text, rows)


def _confirm_delete(
    owner: SubscriptionOwner, button: TelegramBotButton, callback: SubscriptionCallback,
) -> list[Reply]:
    # 用户锁保证确认只被消费一次。关联地址锁必须早于草稿写入，以便后台级联删除。
    draft = owner.drafts().filter(
        button=button, button_module=button.module, action="delete", nonce=callback.nonce, expires_at__gt=timezone.now(),
    ).first()
    if draft is None:
        return _reply(owner.chat_id, EXPIRED)
    entry = _lock_subscription(owner, draft.subscription_id)
    draft.delete()
    if entry is None:
        return _reply(owner.chat_id, UNKNOWN_ADDRESS)
    if callback.action == "cancel":
        return _management_reply(owner, button, entry)
    entry.delete()
    return _reply(owner.chat_id, "已删除该地址的监听。")


def _submenu_replies(
    owner: SubscriptionOwner, button: TelegramBotButton, callback: SubscriptionCallback,
) -> list[Reply]:
    action = callback.action
    if callback.nonce is not None:
        return _confirm_delete(owner, button, callback)

    entry = _lock_subscription(owner, callback.subscription_id)
    if entry is None:
        return _reply(owner.chat_id, UNKNOWN_ADDRESS)
    if action in METRICS:
        _draft(owner, button, "set_threshold", entry, action)
        label = METRICS[action][0]
        limits = "请输入非负整数，0 表示任意非零变化。" if action in {"energy", "bandwidth"} else (
            "请输入正数，最多 6 位小数。"
        )
        return _reply(owner.chat_id, f"{entry.address.address}\n请输入{label}阈值。\n{limits}")
    if action == "delete":
        return _delete_prompt(owner, button, entry)
    if action == "remark":
        _draft(owner, button, "set_remark", entry)
        return _reply(owner.chat_id, f"请输入备注，最多 {MAX_REMARK_LENGTH} 个字符。发送 - 清空，发送 /cancel 取消。")

    owner.drafts().delete()
    if action == "manage":
        return _management_reply(owner, button, entry)
    if action == "metrics":
        return _metrics_reply(owner, button, entry)
    if action in {"incoming", "both"}:
        incoming_only = action == "incoming"
        if entry.incoming_only != incoming_only:
            entry.incoming_only = incoming_only
            entry.save(update_fields=["incoming_only"])
        return _management_reply(owner, button, entry)
    return _change_status(owner, button, entry, action)


def subscription_callback_replies(
    button: TelegramBotButton,
    telegram_bot_id: int,
    telegram_user_id: int,
    action: str | None,
    callback: SubscriptionCallback | None,
) -> list[Reply] | None:
    """在按钮回执事务中处理监听操作，保留现有菜单和占位提示。"""
    uses_subscriptions = callback is not None or action in {"transfer", "resource", "addresses", "threshold"}
    if not is_valid_update_id(telegram_bot_id):
        return _reply(telegram_user_id, "机器人身份尚未确认，请稍后重试。") if uses_subscriptions else None

    users = TelegramUser.objects.select_for_update()
    if not uses_subscriptions:
        user = users.filter(telegram_id=telegram_user_id).first()
        if user is not None:
            owner = SubscriptionOwner(button.bot_id, telegram_bot_id, user)
            owner.drafts().delete()
            if action in {"gram", "price_888"}:
                owner.clear_support_draft()
        return None

    # 所有写入先锁同一个用户行，避免并发新增绕过每位用户的地址上限。
    user, _ = users.get_or_create(telegram_id=telegram_user_id)
    owner = SubscriptionOwner(button.bot_id, telegram_bot_id, user)
    if callback is not None:
        return _submenu_replies(owner, button, callback)
    if action in {"addresses", "threshold"}:
        return _list_addresses(owner, button, action)
    if action in LISTEN_FIELDS:
        _draft(owner, button, action)
    return None


def _begin_listening(
    owner: SubscriptionOwner, button: TelegramBotButton, draft: TronSubscriptionDraft, value: str,
) -> list[Reply]:
    kind = draft.action
    field = LISTEN_FIELDS[kind]
    entries = owner.subscriptions()
    addresses = TronAddress.objects.select_for_update()
    address = addresses.filter(address=value).first()
    entry = entries.select_for_update().filter(address=address).first() if address is not None else None
    if entry is None and entries.count() >= MAX_SUBSCRIPTIONS:
        return _reply(owner.chat_id, f"你最多可以保存 {MAX_SUBSCRIPTIONS} 个监听地址，请先删除一个地址。")

    if address is None:
        address, _ = addresses.get_or_create(address=value, defaults={"admin_managed": False})
    if not address.enabled:
        return _reply(owner.chat_id, "该地址已由管理员停用，请输入其他 TRON 地址。")

    if entry is None:
        defaults = BotSettings.objects.only(
            "tron_default_energy_threshold", "tron_default_bandwidth_threshold",
        ).filter(singleton_key=1).first() or BotSettings()
        entry = TronSubscription.objects.create(
            bot_id=owner.bot_id, telegram_bot_id=owner.telegram_bot_id, user=owner.user, address=address,
            energy_threshold=defaults.tron_default_energy_threshold,
            bandwidth_threshold=defaults.tron_default_bandwidth_threshold,
            **{field: timezone.now()},
        )
    elif getattr(entry, field) is None:
        setattr(entry, field, timezone.now())
        entry.save(update_fields=[field])
    manage = _button(button, "管理这个地址", "manage", entry.pk)
    draft.delete()
    text = f"已开启{KIND_LABELS[kind]}。\n{value}"
    if kind == "resource":
        text += f"\n{RESOURCE_SCOPE}"
    return _reply(owner.chat_id, text, [[manage]])


def _save_threshold(owner: SubscriptionOwner, draft: TronSubscriptionDraft, value: str) -> list[Reply]:
    metric = draft.metric
    if metric not in METRICS:
        draft.delete()
        return _reply(owner.chat_id, EXPIRED)
    if metric in {"usdt", "trx"}:
        amount = int(Decimal(value).scaleb(6)) if AMOUNT_PATTERN.fullmatch(value) else 0
        if not 0 < amount <= MAX_THRESHOLD:
            return _reply(owner.chat_id, "请输入范围内的正数，最多 6 位小数。")
    else:
        amount = int(value) if RESOURCE_PATTERN.fullmatch(value) else -1
        if not 0 <= amount <= MAX_THRESHOLD:
            return _reply(owner.chat_id, "请输入范围内的非负整数。")

    entry = _lock_subscription(owner, draft.subscription_id)
    draft.delete()
    if entry is None:
        return _reply(owner.chat_id, UNKNOWN_ADDRESS)
    label, field = METRICS[metric]
    setattr(entry, field, amount)
    entry.save(update_fields=[field])
    return _reply(owner.chat_id, f"已更新{label}阈值。\n{entry.address.address}")


def _save_remark(
    owner: SubscriptionOwner, button: TelegramBotButton, draft: TronSubscriptionDraft, raw_value: str,
) -> list[Reply]:
    value = raw_value.strip()
    if len(value) > MAX_REMARK_LENGTH or any(category(char) in {"Cc", "Cs", "Zl", "Zp"} for char in raw_value):
        return _reply(owner.chat_id, f"请输入不超过 {MAX_REMARK_LENGTH} 个字符的单行备注。")

    entry = _lock_subscription(owner, draft.subscription_id)
    draft.delete()
    if entry is None:
        return _reply(owner.chat_id, UNKNOWN_ADDRESS)

    remark = "" if value == "-" else value
    if entry.remark != remark:
        entry.remark = remark
        entry.save(update_fields=["remark"])
    return _management_reply(owner, button, entry)


def subscription_message_replies(
    message: MessageUpdate, bot: TelegramBot, telegram_bot_id: int, user: TelegramUser,
) -> list[Reply] | None:
    """消费已持久化的私聊更新，地址或阈值变更与回执同事务提交。"""
    if not is_valid_update_id(telegram_bot_id) or message.private_user_id is None:
        return None
    raw_value = message.message.get("text")
    if not isinstance(raw_value, str) or not raw_value.strip():
        return None
    value = raw_value.strip()
    owner = SubscriptionOwner(bot.pk, telegram_bot_id, user)
    is_cancel = message.command == "/cancel"
    if message.command == "/start" or is_cancel:
        deleted, _ = owner.drafts().delete()
        if is_cancel and deleted:
            return _reply(owner.chat_id, "已取消本次监听操作。")
        return None
    if value.startswith("/"):
        return None

    draft = owner.drafts().first()
    if draft is None:
        return None
    button = next(private_module_entries(
        bot.pk, pk=draft.button_id, module=draft.button_module,
    ), None)
    if draft.expires_at <= timezone.now() or button is None:
        draft.delete()
        return _reply(owner.chat_id, EXPIRED)
    if draft.action == "delete":
        return _reply(owner.chat_id, "请使用确认消息的按钮完成或取消删除。")
    if draft.action == "set_threshold":
        return _save_threshold(owner, draft, value)
    if draft.action == "set_remark":
        return _save_remark(owner, button, draft, raw_value)
    if not is_valid_tron_address(value):
        return _reply(owner.chat_id, "请输入有效的 TRON 地址。")
    if draft.action in LISTEN_FIELDS:
        return _begin_listening(owner, button, draft, value)

    entry = owner.subscriptions().select_related("address").filter(address__address=value).first()
    if entry is None:
        return _reply(owner.chat_id, UNKNOWN_ADDRESS)
    action = draft.action
    draft.delete()
    if action == "addresses":
        return _management_reply(owner, button, entry)
    return _metrics_reply(owner, button, entry)
