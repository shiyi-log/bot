"""统一提供当前菜单的按钮布局和层级校验，供欢迎、导航和 ID 选择器使用。"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from botcore.bot.button_presets import MONITOR_SHORTCUTS, PRICE_888_SHORTCUTS, button_enabled
from botcore.models import TelegramBot, TelegramBotButton


_PRIVATE_MODULES = {
    *MONITOR_SHORTCUTS,
    *PRICE_888_SHORTCUTS,
    TelegramBotButton.Module.NOTIFICATIONS,
    TelegramBotButton.Module.PROFILE, TelegramBotButton.Module.SHOP, TelegramBotButton.Module.RECHARGE,
    TelegramBotButton.Module.BALANCE, TelegramBotButton.Module.ORDERS,
}


def button_visible(bot: TelegramBot, button: TelegramBotButton, private_chat: bool) -> bool:
    if not button_enabled(button.module):
        return False
    if button.placement == TelegramBotButton.Placement.KEYBOARD:
        if not private_chat or not bot.reply_keyboard_visible:
            return False
    elif not bot.inline_buttons_visible:
        return False
    if button.module == TelegramBotButton.Module.CLONE and not bot.clone_enabled:
        return False
    if button.module == TelegramBotButton.Module.WELCOME and not bot.welcome_enabled:
        return False
    return private_chat or button.module not in _PRIVATE_MODULES


def _menu_parents(bot: TelegramBot) -> dict[int, TelegramBotButton]:
    return {
        item.pk: item for item in bot.buttons.filter(enabled=True).exclude(module="").order_by().only(
            "id", "bot_id", "parent_id", "placement", "module", "text", "callback_text", "url",
        )
    }


def menu_path(
    bot: TelegramBot, parent_id: int | None, *, private_chat: bool,
    parents: dict[int, TelegramBotButton] | None = None,
) -> list[TelegramBotButton] | None:
    """从当前菜单向上校验整条路径，停用、跨机器人、断链或循环都视为过期。"""
    if parent_id is None:
        return []
    if parents is None:
        parents = _menu_parents(bot)
    path = []
    seen = set()
    while parent_id is not None:
        button = parents.get(parent_id)
        if button is None or parent_id in seen or not button_visible(bot, button, private_chat):
            return None
        seen.add(parent_id)
        path.append(button)
        parent_id = button.parent_id
    return path


def private_module_entries(bot_id: int, **filters: Any) -> Iterator[TelegramBotButton]:
    """命令和输入草稿按当前父链筛选。多个候选共用一次上级查询，一级入口无需查询。"""
    buttons = TelegramBotButton.objects.select_related("bot").filter(
        bot_id=bot_id, bot__enabled=True, enabled=True, **filters,
    )
    parents = None
    for button in buttons:
        if not button_enabled(button.module):
            continue
        if button.parent_id is not None:
            if parents is None:
                parents = _menu_parents(button.bot)
            if menu_path(button.bot, button.parent_id, private_chat=True, parents=parents) is None:
                continue
        yield button


def _available_buttons(
    bot: TelegramBot, placement: TelegramBotButton.Placement, parent_id: int | None, private_chat: bool,
) -> Iterator[TelegramBotButton]:
    buttons = bot.buttons.filter(enabled=True, placement=placement, parent_id=parent_id)
    for button in buttons.order_by("row", "position", "id"):
        if button_visible(bot, button, private_chat):
            yield button


def build_reply_markup(
    bot: TelegramBot, *, private_chat: bool = False, parent_id: int | None = None,
) -> dict[str, Any] | None:
    """按行构造当前菜单的消息按钮，回调绑定直接上级，避免移动后误触旧消息。"""
    if not bot.inline_buttons_visible:
        return None
    rows: dict[int, list[dict[str, str]]] = {}
    for button in _available_buttons(bot, TelegramBotButton.Placement.INLINE, parent_id, private_chat):
        if button.module:
            prefix = f"child:{parent_id}" if parent_id else "module"
            destination = {"callback_data": f"{prefix}:{button.pk}:{button.module}"}
        else:
            destination = {"url": button.url}
        rows.setdefault(button.row, []).append({"text": button.text, **destination})
    if not rows:
        return None
    layout = list(rows.values())
    if parent_id:
        layout.append([{"text": TelegramBotButton.BACK_TEXT, "callback_data": f"menu_back:{parent_id}"}])
    return {"inline_keyboard": layout}


def build_keyboard_markup(bot: TelegramBot, *, parent_id: int | None = None) -> dict[str, Any] | None:
    if not bot.reply_keyboard_visible:
        return None
    rows: dict[int, list[dict[str, str]]] = {}
    for button in _available_buttons(bot, TelegramBotButton.Placement.KEYBOARD, parent_id, True):
        rows.setdefault(button.row, []).append({"text": button.text})
    if not rows:
        return None
    layout = list(rows.values())
    if parent_id:
        layout.append([{"text": TelegramBotButton.BACK_TEXT}])
    return {"keyboard": layout, "resize_keyboard": True}


def keyboard_parent(bot: TelegramBot, chat_id: int) -> int | None:
    return bot.users.filter(user__telegram_id=chat_id).values_list("keyboard_parent_id", flat=True).first()


def current_keyboard(bot: TelegramBot, parent_id: int | None) -> tuple[int | None, dict[str, Any] | None]:
    """当前菜单被隐藏或清空后，下次刷新恢复一级键盘。"""
    if parent_id and menu_path(bot, parent_id, private_chat=True):
        markup = build_keyboard_markup(bot, parent_id=parent_id)
        if markup:
            return parent_id, markup
    return None, build_keyboard_markup(bot)
