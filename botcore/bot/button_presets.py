"""二级菜单只配置现有动作的显示方式，回调值始终由业务流程生成。"""

from __future__ import annotations

from itertools import groupby
from typing import TypedDict
from unicodedata import category

from django.core.exceptions import ValidationError

from botcore.models import TelegramBotButton


class SubmenuItem(TypedDict):
    text: str
    row: int
    position: int
    enabled: bool


def _preset(*actions: tuple[str, str]) -> dict[str, SubmenuItem]:
    return {
        key: {"text": text, "row": index // 2 + 1, "position": index % 2 + 1, "enabled": True}
        for index, (key, text) in enumerate(actions)
    }


MONITOR_SHORTCUTS = {
    TelegramBotButton.Module.TRON_TRANSFER: "transfer",
    TelegramBotButton.Module.TRON_RESOURCE: "resource",
    TelegramBotButton.Module.TRON_GRAM: "gram",
    TelegramBotButton.Module.TRON_PRICE_888: "price_888",
    TelegramBotButton.Module.TRON_THRESHOLD: "threshold",
    TelegramBotButton.Module.TRON_ADDRESSES: "addresses",
    TelegramBotButton.Module.TRON_BARK: "bark",
}

SUBMENU_PRESETS = {
    "tron_monitor": _preset(*((action, module.label) for module, action in MONITOR_SHORTCUTS.items())),
    "profile": _preset(
        ("home", "我的钱包"), ("deposit", "充值"),
        ("ledger", "余额明细"), ("orders", "我的订单"),
    ),
    "shop": _preset(
        ("products", "商品列表"), ("orders", "我的订单"),
        ("home", "我的钱包"), ("recharges", "充值与记录"),
    ),
    "clone": _preset(("confirm", "确认克隆")),
}


def submenu_presets(module: str, overrides: dict[str, SubmenuItem]) -> dict[str, SubmenuItem]:
    """旧菜单可能已经使用新增入口的默认位置，按实际空位补到后面。"""
    presets = SUBMENU_PRESETS.get(module, {})
    if module != "tron_monitor" or "bark" in overrides:
        return presets
    bark = presets["bark"]
    occupied = {item["row"] for item in overrides.values() if item["position"] == bark["position"]}
    if bark["row"] not in occupied:
        return presets
    row = next(row for row in range(bark["row"] + 1, 21) if row not in occupied)
    return {**presets, "bark": {**bark, "row": row}}


def clean_submenu(module: str, data: object) -> dict[str, SubmenuItem]:
    """仅保存与预设不同的动作。停用的按钮也保留位置，避免重新启用时冲突。"""
    presets = SUBMENU_PRESETS.get(module, {})
    if not isinstance(data, dict) or not data.keys() <= presets.keys():
        raise ValidationError({"submenu": "请仅配置当前模块预设的二级按钮。"})
    changes: dict[str, SubmenuItem] = {}
    for action, item in data.items():
        preset = presets[action]
        if not isinstance(item, dict) or item.keys() != preset.keys():
            raise ValidationError({"submenu": "每个二级按钮需且仅需设置文字、行号、列号和启用状态。"})
        text = item["text"].strip() if isinstance(item["text"], str) else ""
        if not text or len(text) > 64 or any(category(c) in {"Cc", "Cs", "Zl", "Zp"} for c in text):
            raise ValidationError({"submenu": "二级按钮文字应为 1 至 64 个字符的单行文本。"})
        row, position, enabled = item["row"], item["position"], item["enabled"]
        if type(row) is not int or not 1 <= row <= 20:
            raise ValidationError({"submenu": "二级按钮的行号应为 1 至 20 的整数。"})
        if type(position) is not int or not 1 <= position <= 8:
            raise ValidationError({"submenu": "二级按钮的列号应为 1 至 8 的整数。"})
        if not isinstance(enabled, bool):
            raise ValidationError({"submenu": "二级按钮的启用状态必须为布尔值。"})
        normalized = SubmenuItem(text=text, row=row, position=position, enabled=enabled)
        if normalized != preset:
            changes[action] = normalized

    effective = submenu_presets(module, data) | changes
    if effective and not any(item["enabled"] for item in effective.values()):
        raise ValidationError({"submenu": "请至少启用一个二级按钮。"})
    slots = {(item["row"], item["position"]) for item in effective.values()}
    if len(slots) != len(effective):
        raise ValidationError({"submenu": "二级按钮的行列位置不能重复。"})
    return changes


def _submenu_item(button: TelegramBotButton, action: str) -> SubmenuItem | None:
    preset = submenu_presets(button.module, button.submenu).get(action)
    if preset is None:
        return None
    return button.submenu.get(action, preset)


def submenu_action_enabled(button: TelegramBotButton, action: str) -> bool:
    """旧消息上的动作必须仍属于当前模块且未被停用。"""
    item = _submenu_item(button, action)
    return item is not None and item["enabled"]


def render_submenu(button: TelegramBotButton, actions: dict[str, str]) -> list[list[dict[str, str]]]:
    """按当前按钮配置排列可用动作，跳过未提供回调的动作及空行。"""
    keys = []
    for action, callback in actions.items():
        item = _submenu_item(button, action)
        if item and item["enabled"]:
            keys.append((item["row"], item["position"], {"text": item["text"], "callback_data": callback}))
    keys.sort(key=lambda key: key[:2])
    return [[key[2] for key in row] for _, row in groupby(keys, key=lambda key: key[0])]
