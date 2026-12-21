"""+888 私聊菜单、阈值输入和订阅管理。行情只在发送阶段获取。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from django.db.models import QuerySet
from django.utils import timezone

from botcore.bot.button_layout import private_module_entries
from botcore.bot.button_presets import PRICE_888_PRESETS, PRICE_888_SHORTCUTS, render_submenu, submenu_action_enabled
from botcore.bot.commerce_navigation import MISSING_IDENTITY, menu_reply
from botcore.bot.price_888_quotes import category
from botcore.bot.recharge_drafts import recharge_drafts
from botcore.bot.subscription_drafts import SubscriptionOwner, begin_subscription_input
from botcore.bot.transport import is_valid_update_id
from botcore.models import Price888Watch, TelegramBot, TelegramBotButton, TelegramUser, TronSubscriptionDraft
from botcore.network import network_enabled

if TYPE_CHECKING:
    from botcore.bot.updates import Reply


Module = TelegramBotButton.Module
SOURCES = {
    "m": Module.TRON_MONITOR, "s": Module.TRON_PRICE_888,
    "f": Module.PRICE_888_FLOOR, "r": Module.PRICE_888_RATE, "w": Module.PRICE_888_MINE,
}
PREFIXES = {module: prefix for prefix, module in SOURCES.items()}
KEYWORDS = {
    "888价格监听": "home", "888价格监控": "home",
    "📊 地板价": "floor", "地板价": "floor",
    "💱 汇率": "rate", "汇率": "rate",
    "📋 我的监控": "mine", "我的监控": "mine",
}
CALLBACK = re.compile(
    r"p8:(0|[msfrw][1-9][0-9]{0,18}):"
    r"(home|back|floor|rate|mine|(?:top|view|set)[01]|edit[01](?:TON|USD)|(?:pause|resume|drop|ok|cancel):[0-9a-f]{32})"
)
AMOUNT = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,2})?")
STALE = "这项监控已变更，请重新打开「我的监控」。"


@dataclass(frozen=True)
class Price888Action:
    button_id: int
    module: str
    action: str


def _entry(action: str) -> str:
    """同一功能的后续操作遵守相同的按钮开关，包括报价刷新和阈值确认。"""
    if action in {"home", "back", "rate"}:
        return action
    return "floor" if action in {"floor", "top0", "top1"} else "mine"


def parse_price_888_callback(data: str) -> Price888Action | None:
    match = CALLBACK.fullmatch(data)
    if not match:
        return None
    source, action = match.groups()
    if action == "back" and not source.startswith("m"):
        return None
    if source == "0":
        return Price888Action(0, Module.TRON_PRICE_888, action)
    button_id = int(source[1:])
    module = SOURCES[source[0]]
    shortcut = PRICE_888_SHORTCUTS.get(module)
    if not is_valid_update_id(button_id) or (shortcut and shortcut != _entry(action)):
        return None
    return Price888Action(button_id, module, action)


def _preset_name(button: TelegramBotButton | None, entry: str) -> str:
    return f"price_888.{entry}" if button and button.module == Module.TRON_MONITOR else entry


def disabled_price_888_entry(button: TelegramBotButton, action: str) -> str:
    """仅校验当前来源的预设。直达按钮由模块和父链校验，命令入口不依赖按钮。"""
    if button.module in PRICE_888_SHORTCUTS:
        return ""
    nested = button.module == Module.TRON_MONITOR
    if nested and not submenu_action_enabled(button, "price_888"):
        return "这个二级按钮已停用，请重新打开菜单。"
    entry = _entry(action)
    if entry in PRICE_888_PRESETS and not submenu_action_enabled(button, _preset_name(button, entry)):
        level = "三级" if nested else "二级"
        return f"这个{level}按钮已停用，请重新打开菜单。"
    return ""


def _callback(button: TelegramBotButton | None, action: str) -> str:
    source = f"{PREFIXES[button.module]}{button.pk}" if button else "0"
    return f"p8:{source}:{action}"


def _key(button: TelegramBotButton | None, label: str, action: str) -> dict[str, str]:
    return {"text": label, "callback_data": _callback(button, action)}


def _preset_rows(button: TelegramBotButton | None, *entries: str) -> list[list[dict[str, str]]]:
    # 命令入口沿用同一份默认布局，不写入后台按钮。
    layout = button or TelegramBotButton(module=Module.TRON_PRICE_888)
    return render_submenu(layout, {_preset_name(button, key): _callback(button, key) for key in entries})


def _back_to_home(button: TelegramBotButton | None) -> list[list[dict[str, str]]]:
    if button and button.module in PRICE_888_SHORTCUTS:
        return []
    return [[_key(button, "🔙 返回", "home")]]


def price_888_home(chat_id: int, button: TelegramBotButton | None = None) -> Reply:
    rows = _preset_rows(button, *PRICE_888_PRESETS)
    prompt = "查看在售号码，或按 TON 和美元设置到价提醒。"
    if sum(map(len, rows)) < len(PRICE_888_PRESETS):
        prompt = "请选择下方功能。"
    if button and button.module == Module.TRON_MONITOR:
        rows.append([_key(button, TelegramBotButton.BACK_TEXT, "back")])
    return menu_reply(chat_id, f"💎 +888 价格监控\n{prompt}", rows)


def _categories(button: TelegramBotButton | None, action: str) -> list[dict[str, str]]:
    return [_key(button, category(bool(index)), f"{action}{index}") for index in (0, 1)]


def _watches(owner: SubscriptionOwner) -> QuerySet[Price888Watch]:
    return Price888Watch.objects.filter(bot_id=owner.bot_id, telegram_bot_id=owner.telegram_bot_id, user=owner.user)


def _state(watch: Price888Watch, market_enabled: bool) -> str:
    if not watch.enabled:
        return "已暂停"
    if not market_enabled:
        return "等待行情服务开启"
    return "已提醒，等待回升" if watch.triggered else "监控中"


def _overview(owner: SubscriptionOwner, button: TelegramBotButton | None) -> Reply:
    lines = ["📋 我的监控"]
    market_enabled = network_enabled("price_888")
    watches = list(_watches(owner).order_by("currency"))
    for no_four in (False, True):
        lines.append(f"\n{category(no_four)}")
        items = [
            f"≤ {w.threshold:,.2f} {w.currency} · {_state(w, market_enabled)}"
            for w in watches if w.no_four == no_four
        ]
        lines.extend(items or ["未订阅"])
    if not market_enabled:
        lines.append("\n行情服务已停用，当前不会发送提醒。")
    lines.append("\n请选择要管理的号码类型。")
    return menu_reply(owner.chat_id, "\n".join(lines), [
        _categories(button, "view"), *_back_to_home(button),
    ])


def _detail(owner: SubscriptionOwner, button: TelegramBotButton | None, no_four: bool, notice: str = "") -> Reply:
    market_enabled = network_enabled("price_888")
    watches = list(_watches(owner).filter(no_four=no_four).order_by("currency"))
    lines = [f"{category(no_four)}监控"]
    if notice:
        lines.append(notice)
    if not watches:
        lines.append("\n状态：未订阅\n尚未设置该类型的价格监控。")
    rows = []
    for watch in watches:
        lines.append(f"\n{watch.currency} ≤ {watch.threshold:,.2f} · {_state(watch, market_enabled)}")
        verb, action = ("暂停", "pause") if watch.enabled else ("恢复", "resume")
        rows.append([
            _key(button, f"{verb} {watch.currency}", f"{action}:{watch.revision.hex}"),
            _key(button, f"删除 {watch.currency}", f"drop:{watch.revision.hex}"),
        ])
    if not market_enabled:
        lines.append("\n行情服务已停用，当前不会发送提醒。")
    rows.append([_key(button, "⚙️ 调整阈值" if watches else "➕ 设置阈值", f"set{int(no_four)}")])
    rows.append([_key(button, "🔙 返回", "mine")])
    return menu_reply(owner.chat_id, "\n".join(lines), rows)


def _reset_watch(watch: Price888Watch) -> None:
    # 改价或切换状态即撤回旧租约，旧任务的确认不得覆盖新的设置。
    watch.triggered = False
    watch.lease_id = None
    watch.next_check_at = timezone.now()
    watch.revision = uuid4()
    watch.save(update_fields=["threshold", "enabled", "triggered", "lease_id", "next_check_at", "revision"])


def _change_watch(
    owner: SubscriptionOwner, button: TelegramBotButton | None, action: str, revision: str,
) -> Reply:
    if action in {"ok", "cancel"}:
        # 旧消息里的确认和取消只能影响原来的输入，不能清除后来打开的阈值设置。
        draft = owner.drafts().filter(
            button=button, button_module=button.module if button else "", action="price_888",
            nonce=UUID(hex=revision), expires_at__gt=timezone.now(),
        ).first()
        if not draft or (action == "ok" and not draft.metric.startswith("del")):
            return menu_reply(owner.chat_id, STALE)
        metric = draft.metric.removeprefix("del")
        no_four, currency = metric[0] == "1", metric[1:]
        draft.delete()
        if action == "cancel":
            return _detail(owner, button, no_four)
        _watches(owner).filter(no_four=no_four, currency=currency).delete()
        return _detail(owner, button, no_four, f"已删除 {currency} 监控。")

    watch = _watches(owner).select_for_update().filter(revision=UUID(hex=revision)).first()
    if not watch or (action == "pause" and not watch.enabled) or (action == "resume" and watch.enabled):
        return menu_reply(owner.chat_id, STALE)
    if action == "drop":
        recharge_drafts(owner.bot_id, owner.telegram_bot_id, owner.chat_id).delete()
        metric = f"del{int(watch.no_four)}{watch.currency}"
        draft = begin_subscription_input(owner, button, "price_888", metric=metric)
        return menu_reply(owner.chat_id, f"确认删除{category(watch.no_four)} ≤ {watch.threshold:,.2f} {watch.currency} 的提醒？", [[
            _key(button, "确认删除", f"ok:{draft.nonce.hex}"),
            _key(button, "取消", f"cancel:{draft.nonce.hex}"),
        ]])
    owner.drafts().filter(action="price_888").delete()
    watch.enabled = action == "resume"
    _reset_watch(watch)
    return _detail(owner, button, watch.no_four)


def price_888_reply(
    bot: TelegramBot, telegram_bot_id: int, chat_id: int, action: str, button: TelegramBotButton | None = None,
) -> Reply:
    """用户行锁与更新收据同事务。查询菜单不使用外部网络，也不写入订阅。"""
    if action in {"rate", "top0", "top1"}:
        rows = [[_key(button, "🔄 刷新", action)]]
        for row in _preset_rows(button, "mine"):
            rows[0].extend(row)
        if action != "rate":
            rows.append(_categories(button, "top"))
        rows.extend(_back_to_home(button))
        reply = menu_reply(chat_id, "", rows)
        reply["price_888_request"] = {"top0": "all", "top1": "no4", "rate": "rate"}[action]
        return reply
    if action == "floor":
        return menu_reply(chat_id, "请选择号码类型：", [
            _categories(button, "top"), *_back_to_home(button),
        ])
    if action == "home" and not is_valid_update_id(telegram_bot_id):
        return price_888_home(chat_id, button)
    if not is_valid_update_id(telegram_bot_id) or not TelegramBot.objects.filter(
        pk=bot.pk, enabled=True, telegram_id=telegram_bot_id,
    ).exists():
        return menu_reply(chat_id, MISSING_IDENTITY)
    user, _ = TelegramUser.objects.select_for_update().get_or_create(telegram_id=chat_id)
    owner = SubscriptionOwner(bot.pk, telegram_bot_id, user)
    if ":" in action:
        return _change_watch(owner, button, *action.split(":"))
    owner.drafts().filter(action="price_888").delete()
    if action == "home":
        return price_888_home(chat_id, button)
    if action == "mine":
        return _overview(owner, button)
    if action.startswith("view"):
        return _detail(owner, button, action[-1] == "1")
    if action.startswith("set"):
        kind = action[-1]
        return menu_reply(chat_id, f"{category(kind == '1')} · 请选择计价单位。\n两种阈值可同时生效。", [
            [_key(button, "💎 TON", f"edit{kind}TON"), _key(button, "💵 美元 USD", f"edit{kind}USD")],
            [_key(button, "🔙 返回", f"view{kind}")],
        ])
    if action.startswith("edit"):
        recharge_drafts(bot.pk, telegram_bot_id, chat_id).delete()
        kind, currency = action[4], action[5:]
        draft = begin_subscription_input(owner, button, "price_888", metric=action[4:])
        return menu_reply(chat_id, (
            f"{category(kind == '1')} · 请输入 {currency} 阈值。\n"
            "请输入正数，最多 12 位整数、2 位小数。\n"
            "首次检测到地板价不高于阈值时提醒，回升到阈值以上后可再次触发。\n"
            "10 分钟内有效，发送 /cancel 取消。"
        ), [[_key(button, "取消", f"cancel:{draft.nonce.hex}")]])
    return menu_reply(chat_id, STALE)


def price_888_input(owner: SubscriptionOwner, draft: TronSubscriptionDraft, value: str) -> Reply:
    """只在原身份、来源按钮和完整路径仍然有效时保存。命令入口不依赖按钮。"""
    bot = TelegramBot.objects.filter(pk=owner.bot_id, enabled=True, telegram_id=owner.telegram_bot_id).first()
    button = None
    if draft.button_id:
        button = next(private_module_entries(owner.bot_id, pk=draft.button_id, module=draft.button_module), None)
    if not bot or draft.expires_at <= timezone.now() or (draft.button_id and not button):
        draft.delete()
        return menu_reply(owner.chat_id, "这次输入已失效，请发送 /888 重新设置。")
    if button and (reason := disabled_price_888_entry(button, "mine")):
        draft.delete()
        return menu_reply(owner.chat_id, reason)
    if action := KEYWORDS.get(value):
        draft.delete()
        return price_888_reply(bot, owner.telegram_bot_id, owner.chat_id, action)
    if draft.metric.startswith("del"):
        return menu_reply(owner.chat_id, "请点击确认删除或发送 /cancel 取消。")
    if not AMOUNT.fullmatch(value) or Decimal(value) <= 0:
        return menu_reply(owner.chat_id, "请输入正数，最多 12 位整数、2 位小数。发送 /cancel 取消。")
    no_four, currency = draft.metric[0] == "1", draft.metric[1:]
    threshold = Decimal(value)
    watch, created = Price888Watch.objects.select_for_update().get_or_create(
        bot_id=owner.bot_id, telegram_bot_id=owner.telegram_bot_id, user=owner.user,
        no_four=no_four, currency=currency, defaults={"threshold": threshold},
    )
    if not created and (not watch.enabled or watch.threshold != threshold):
        watch.threshold = threshold
        watch.enabled = True
        _reset_watch(watch)
    draft.delete()
    return _detail(owner, button, no_four, f"已保存 {currency} 阈值。")
