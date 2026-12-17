"""多级预设只配置现有动作的显示方式，回调值始终由业务流程生成。"""

from __future__ import annotations

from itertools import groupby
from typing import TypedDict
from unicodedata import category

from django.core.exceptions import ValidationError

from botcore.models import TelegramBotButton
from botcore.modules import module_enabled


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

PRICE_888_SHORTCUTS = {
    TelegramBotButton.Module.PRICE_888_FLOOR: "floor",
    TelegramBotButton.Module.PRICE_888_RATE: "rate",
    TelegramBotButton.Module.PRICE_888_MINE: "mine",
}
PRICE_888_PRESETS = _preset(("floor", "📊 地板价"), ("rate", "💱 汇率"), ("mine", "📋 我的监控"))

# 直达按钮按实际功能归属。独立行情和 Bark 入口不依赖地址监控。
_BUTTON_MODULES = {
    **{module: ("tron",) for module in MONITOR_SHORTCUTS},
    **{module: ("price_888",) for module in PRICE_888_SHORTCUTS},
    "tron_monitor": ("tron",), "tron_price_888": ("price_888",), "tron_bark": ("bark",),
    "user_id": ("id_query",), "group_id": ("id_query",), "channel_id": ("id_query",),
    "balance": ("profile", "commerce"), "shop": ("commerce",),
    "menu": (), "preset": (), "": (),
}
_SUBMENU_MODULES = {
    "home": ("commerce", "profile"), "ledger": ("commerce", "profile"),
    "deposit": ("recharge",), "recharges": ("recharge",),
    "products": ("products",), "orders": ("orders",),
    "bark": ("bark",), "price_888": ("price_888",),
}


def button_enabled(module: str) -> bool:
    """菜单展示、用户输入与旧回调统一核对后台开关。"""
    return module_enabled("buttons", *_BUTTON_MODULES.get(module, (module,)))


SUBMENU_PRESETS = {
    "tron_monitor": {
        **_preset(*((action, module.label) for module, action in MONITOR_SHORTCUTS.items())),
        **{f"price_888.{action}": item for action, item in PRICE_888_PRESETS.items()},
    },
    "tron_price_888": PRICE_888_PRESETS,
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
    occupied = {
        item["row"] for action, item in overrides.items()
        if "." not in action and item["position"] == bark["position"]
    }
    if bark["row"] not in occupied:
        return presets
    row = next(row for row in range(bark["row"] + 1, 21) if row not in occupied)
    return {**presets, "bark": {**bark, "row": row}}


def clean_submenu(module: str, data: object) -> dict[str, SubmenuItem]:
    """仅保存与预设不同的动作。停用的按钮也保留位置，避免重新启用时冲突。"""
    presets = SUBMENU_PRESETS.get(module, {})
    if not isinstance(data, dict) or not data.keys() <= presets.keys():
        raise ValidationError({"submenu": "请仅配置当前模块的预设按钮。"})
    changes: dict[str, SubmenuItem] = {}
    for action, item in data.items():
        preset = presets[action]
        level = "三级" if "." in action else "二级"
        if not isinstance(item, dict) or item.keys() != preset.keys():
            raise ValidationError({"submenu": f"每个{level}按钮需且仅需设置文字、行号、列号和启用状态。"})
        text = item["text"].strip() if isinstance(item["text"], str) else ""
        if not text or len(text) > 64 or any(category(c) in {"Cc", "Cs", "Zl", "Zp"} for c in text):
            raise ValidationError({"submenu": f"{level}按钮文字应为 1 至 64 个字符的单行文本。"})
        row, position, enabled = item["row"], item["position"], item["enabled"]
        if type(row) is not int or not 1 <= row <= 20:
            raise ValidationError({"submenu": f"{level}按钮的行号应为 1 至 20 的整数。"})
        if type(position) is not int or not 1 <= position <= 8:
            raise ValidationError({"submenu": f"{level}按钮的列号应为 1 至 8 的整数。"})
        if not isinstance(enabled, bool):
            raise ValidationError({"submenu": f"{level}按钮的启用状态必须为布尔值。"})
        normalized = SubmenuItem(text=text, row=row, position=position, enabled=enabled)
        if normalized != preset:
            changes[action] = normalized

    # 旧的二级动作名保持不变，三级动作带上级前缀，每组独立分配布局。
    groups: dict[str, list[SubmenuItem]] = {}
    for action, item in (submenu_presets(module, data) | changes).items():
        groups.setdefault(action.rpartition(".")[0], []).append(item)
    for parent, items in groups.items():
        level = "三级" if parent else "二级"
        if not any(item["enabled"] for item in items):
            raise ValidationError({"submenu": f"请至少启用一个{level}按钮。"})
        if len({(item["row"], item["position"]) for item in items}) != len(items):
            raise ValidationError({"submenu": f"{level}按钮的行列位置不能重复。"})
    return changes


def _submenu_item(button: TelegramBotButton, action: str) -> SubmenuItem | None:
    modules = _SUBMENU_MODULES.get(action.partition(".")[0])
    if modules and not module_enabled(*modules):
        return None
    presets = submenu_presets(button.module, button.submenu)
    if action not in presets:
        return None
    parent = action.rpartition(".")[0]
    if parent and not button.submenu.get(parent, presets[parent])["enabled"]:
        return None
    return button.submenu.get(action, presets[action])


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
