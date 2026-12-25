"""分派 Telegram 模块按钮并生成对应的会话回复。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from botcore.bot.admin_operations import clone_bot
from botcore.bot.bark_menu import BarkCallback, bark_reply, parse_bark_callback
from botcore.bot.button_copy import with_callback_text
from botcore.bot.button_layout import keyboard_parent, menu_path, private_module_entries
from botcore.bot.button_navigation import attach_children, go_back
from botcore.bot.button_presets import (
    MONITOR_SHORTCUTS, PRICE_888_SHORTCUTS, button_enabled, render_submenu, submenu_action_enabled,
)
from botcore.bot.commerce_menu import ShopCallback, parse_shop_callback, shop_menu_reply
from botcore.bot.commerce_navigation import MISSING_IDENTITY
from botcore.bot.id_query import ID_MODULES, id_button_reply
from botcore.bot.order_menu import OrderCallback, order_key, order_menu_reply, parse_order_callback
from botcore.bot.price_888_menu import (
    KEYWORDS as PRICE_888_KEYWORDS,
    Price888Action,
    disabled_price_888_entry,
    parse_price_888_callback,
    price_888_home,
    price_888_reply,
)
from botcore.bot.profile import profile_text
from botcore.bot.recharge_drafts import recharge_drafts
from botcore.bot.transport import MAX_TELEGRAM_IDENTIFIER, is_valid_update_id
from botcore.bot.tron_subscription_menu import (
    RESOURCE_SCOPE,
    SubscriptionCallback,
    parse_subscription_callback,
    subscription_callback_replies,
)
from botcore.bot.usdt_price import PriceQuery, parse_price_callback, price_keyword, price_reply
from botcore.bot.wallet_menu import WalletCallback, parse_wallet_callback, wallet_key, wallet_menu_reply
from botcore.commerce.services import ShopOwner
from botcore.middleware.welcome import build_welcome_markup, render_welcome, welcome_enabled
from botcore.models import TelegramBot, TelegramBotButton, TelegramModuleClone, TelegramUser, TronAddress, TronSubscription
from botcore.modules import module_enabled
from botcore.tron.addresses import is_valid_tron_address

if TYPE_CHECKING:
    from botcore.bot.updates import MessageUpdate, Reply


CLONE_SIGNATURE_LENGTH = 22
MODULE_CALLBACK_PATTERN = re.compile(
    r"module:([1-9][0-9]{0,18}):(" + "|".join(map(re.escape, TelegramBotButton.Module.values)) + ")"
    rf"(?::(?:confirm:([0-9a-f]{{{CLONE_SIGNATURE_LENGTH}}})|([a-z][a-z0-9_]{{0,15}})))?",
)
MONITOR_PROMPT = "发送 /monitor TRON地址，查询这个地址已保存的监控快照。"
DISABLED_PROMPT = "此功能已停用。"
TRON_ADDRESS_PROMPT = "请输入要监听的 TRON 地址。"
MONITOR_MENU_ACTIONS = {
    "transfer": ("转账监听", TRON_ADDRESS_PROMPT),
    "resource": ("资源监听", f"{RESOURCE_SCOPE}\n{TRON_ADDRESS_PROMPT}"),
    "gram": ("gram地址监听", "请输入要监听的地址。"),
    "price_888": ("888价格监听", ""),
    "threshold": ("监听阈值设置", "请输入要设置的监听阈值。"),
    "addresses": ("地址管理", "请输入要管理的地址。"),
    "bark": ("Bark 通知", "发送 /bark 管理自己的设备。"),
}


@dataclass(frozen=True)
class ButtonCallback:
    """关联到 Telegram 消息的模块按钮回调。"""

    callback_id: str
    sender: dict[str, Any]
    chat: dict[str, Any]
    button_id: int
    module: str
    confirmation: str | None
    monitor_action: str | None
    subscription_action: SubscriptionCallback | None = None
    shop_action: ShopCallback | None = None
    account_action: WalletCallback | OrderCallback | None = None
    price_action: PriceQuery | None = None
    price_888_action: Price888Action | None = None
    menu_parent_id: int | None = None
    back: bool = False
    bark_action: BarkCallback | None = None

    @property
    def chat_id(self) -> int:
        return self.chat["id"]


def parse_button_callback(update: dict[str, Any]) -> ButtonCallback | None:
    """解析受支持的按钮回调并校验发送者和会话标识。"""
    query = update.get("callback_query")
    if not isinstance(query, dict):
        return None
    callback_id = query.get("id")
    sender = query.get("from")
    message = query.get("message")
    data = query.get("data")
    if (
        not isinstance(callback_id, str) or not callback_id
        or not isinstance(sender, dict) or not is_valid_update_id(sender.get("id"))
        or sender.get("is_bot") is True or not isinstance(message, dict)
        or not isinstance(data, str)
    ):
        return None
    chat = message.get("chat")
    if not isinstance(chat, dict) or chat.get("type") not in ("private", "group", "supergroup"):
        return None
    chat_id = chat.get("id")
    if type(chat_id) is not int or not 0 < abs(chat_id) <= MAX_TELEGRAM_IDENTIFIER:
        return None
    if back := re.fullmatch(r"menu_back:([1-9][0-9]{0,18})", data):
        current = int(back[1])
        if not is_valid_update_id(current):
            return None
        return ButtonCallback(
            callback_id, sender, chat, current, TelegramBotButton.Module.MENU, None, None, back=True,
        )
    if child := re.fullmatch(r"child:([1-9][0-9]{0,18}):([1-9][0-9]{0,18}):([a-z_0-9]{1,16})", data):
        parent_id, button_id = int(child[1]), int(child[2])
        if not is_valid_update_id(parent_id) or not is_valid_update_id(button_id) or (
            child[3] not in TelegramBotButton.Module.values
        ):
            return None
        return ButtonCallback(
            callback_id, sender, chat, button_id, child[3], None, None, menu_parent_id=parent_id,
        )
    match = MODULE_CALLBACK_PATTERN.fullmatch(data)
    if match is None:
        bark = parse_bark_callback(data)
        if bark and chat["type"] == "private" and chat_id == sender["id"]:
            return ButtonCallback(
                callback_id, sender, chat, 0, TelegramBotButton.Module.TRON_MONITOR,
                None, "bark", bark_action=bark,
            )
        price_888 = parse_price_888_callback(data)
        if price_888 and chat["type"] == "private" and chat_id == sender["id"]:
            return ButtonCallback(
                callback_id, sender, chat, price_888.button_id, price_888.module, None, None,
                price_888_action=price_888,
            )
        price = parse_price_callback(data, message)
        if price is not None:
            return ButtonCallback(
                callback_id, sender, chat, price.button_id, TelegramBotButton.Module.USDT_PRICE,
                None, None, price_action=price,
            )
        subscription = parse_subscription_callback(data)
        if subscription is not None:
            return ButtonCallback(
                callback_id, sender, chat, subscription.button_id, subscription.module,
                None, None, subscription_action=subscription,
            )
        shop_action = parse_shop_callback(data)
        if shop_action is not None:
            return ButtonCallback(
                callback_id, sender, chat, shop_action.button_id, TelegramBotButton.Module.SHOP,
                None, None, shop_action=shop_action,
            )
        account_action = parse_wallet_callback(data) or parse_order_callback(data)
        if account_action is not None:
            return ButtonCallback(
                callback_id, sender, chat, account_action.button_id, account_action.module,
                None, None, account_action=account_action,
            )
        return None
    identifier, module, confirmation, monitor_action = match.groups()
    button_id = int(identifier)
    if not is_valid_update_id(button_id) or (confirmation and module != TelegramBotButton.Module.CLONE):
        return None
    if monitor_action and (
        module != TelegramBotButton.Module.TRON_MONITOR or monitor_action not in MONITOR_MENU_ACTIONS
    ):
        return None
    return ButtonCallback(callback_id, sender, chat, button_id, module, confirmation, monitor_action)


def _clone_signature(button: TelegramBotButton, telegram_user_id: int) -> str:
    # 签名绑定来源机器人、按钮和用户，并给 Telegram 的回调字节上限留出空间。
    binding = f"{button.bot_id}:{button.pk}:{telegram_user_id}"
    digest = salted_hmac("botcore.telegram-module-clone-confirmation", binding, algorithm="sha256").hexdigest()
    return digest[:CLONE_SIGNATURE_LENGTH]


def _create_module_clone(source: TelegramBot, telegram_user_id: int) -> bool:
    """同一用户重复请求同一来源机器人时只创建一个停用副本。"""
    requests = TelegramModuleClone.objects.filter(source=source, telegram_user_id=telegram_user_id)
    if requests.exists():
        return False
    try:
        with transaction.atomic():
            clone = clone_bot(source, requested_name="", requested_env_var="")
            TelegramModuleClone.objects.create(source=source, telegram_user_id=telegram_user_id, clone=clone)
    except IntegrityError:
        # 先回滚竞争失败时创建的副本，再读回成功的请求。其他写入失败交给轮询重试。
        if requests.exists():
            return False
        raise
    return True


def _reply(
    chat_id: int, text: str, reply_markup: dict[str, Any] | None = None, *, entry: TelegramBotButton | None = None,
) -> list[Reply]:
    reply: Reply = {"chat_id": chat_id, "text": text, "reply_markup": reply_markup}
    return [with_callback_text(entry, reply) if entry else reply]


def _monitor_menu_replies(
    button: TelegramBotButton, telegram_bot_id: int, user_id: int, callback: ButtonCallback | None,
) -> list[Reply]:
    subscription = callback.subscription_action if callback is not None else None
    shortcut = MONITOR_SHORTCUTS.get(button.module) if subscription is None else None
    action = shortcut or (callback.monitor_action if callback is not None else None)
    replies = subscription_callback_replies(
        button, telegram_bot_id, user_id, action, subscription,
    )
    if action == "bark":
        replies = [bark_reply(button.bot, telegram_bot_id, user_id)]
    elif action == "price_888":
        replies = [price_888_home(user_id, button)]
    elif replies is None and action is not None:
        label, prompt = MONITOR_MENU_ACTIONS[action]
        replies = _reply(user_id, f"{label}\n{prompt}")
    if replies is not None:
        if shortcut and is_valid_update_id(telegram_bot_id):
            replies[0] = with_callback_text(button, replies[0])
        return replies

    return _monitor_home(button, user_id)


def _monitor_home(button: TelegramBotButton, user_id: int) -> list[Reply]:
    prefix = f"module:{button.pk}:{button.module}"
    actions = {action: f"{prefix}:{action}" for action in MONITOR_MENU_ACTIONS}
    rows = render_submenu(button, actions)
    return _reply(user_id, f"地址监听\n请选择功能。\n\n{MONITOR_PROMPT}" if rows else MONITOR_PROMPT,
                  {"inline_keyboard": rows} if rows else None, entry=button)


def _submenu_action(callback: ButtonCallback) -> str | None:
    """按稳定动作识别二级入口，三级详情、返回与提交沿用各模块自己的校验。"""
    if callback.monitor_action:
        return callback.monitor_action
    if callback.confirmation:
        return "confirm"
    if callback.shop_action:
        if callback.shop_action.action in {"products", "pick", "quote", "commit", "subs", "renew", "plan"}:
            return "products"
        if callback.shop_action.action in {"orders", "recharges"}:
            return callback.shop_action.action
    action = callback.account_action
    if not action or callback.module not in (TelegramBotButton.Module.PROFILE, TelegramBotButton.Module.SHOP):
        return None
    if isinstance(action, OrderCallback):
        return "orders" if action.action == "list" else None
    if action.action in {"deposit", "add", "trx", "usdt"}:
        return "deposit" if callback.module == TelegramBotButton.Module.PROFILE else "recharges"
    if action.action == "home" or (callback.module == TelegramBotButton.Module.PROFILE and action.action == "ledger"):
        return action.action
    return None


def module_replies(callback: ButtonCallback, bot: TelegramBot, telegram_bot_id: int = 0) -> list[Reply]:
    """按机器人的当前配置验证按钮并生成模块回复。"""
    private = callback.chat["type"] == "private" and callback.chat_id == callback.sender["id"]
    if (
        (callback.button_id and not button_enabled(callback.module))
        or (callback.bark_action and not module_enabled("bark"))
        or (callback.price_888_action and not module_enabled("price_888"))
        or (callback.price_action and not module_enabled("usdt_price"))
    ):
        return _reply(callback.chat_id, DISABLED_PROMPT)
    if callback.bark_action and private:
        return [bark_reply(bot, telegram_bot_id, callback.chat_id, callback=callback.bark_action)]
    if callback.back:
        source = TelegramBot.objects.filter(pk=bot.pk, enabled=True, inline_buttons_visible=True).first()
        if not source or (callback.chat["type"] == "private" and not private):
            return _reply(callback.chat_id, "这个按钮已失效。发送 /start 获取当前菜单。")
        return go_back(source, callback.button_id, callback.sender, callback.chat, telegram_bot_id, _private_menu)
    if callback.price_888_action and not callback.button_id:
        source = TelegramBot.objects.filter(pk=bot.pk, enabled=True).first()
        if not source or not private:
            return []
        return [price_888_reply(source, telegram_bot_id, callback.chat_id, callback.price_888_action.action)]
    if callback.price_action and not callback.button_id:
        # 命令与关键词触发的报价没有来源按钮。
        if not TelegramBot.objects.filter(pk=bot.pk, enabled=True).exists():
            return []
        return [price_reply(callback.chat_id, callback.price_action)]
    button = TelegramBotButton.objects.select_related("bot").filter(
        pk=callback.button_id, bot_id=bot.pk, bot__enabled=True, module=callback.module, enabled=True,
    ).first()
    # 显示开关只影响菜单入口，已经开始的模块交互仍可继续。
    menu_entry = not (
        callback.confirmation or callback.monitor_action or callback.subscription_action
        or callback.shop_action or callback.account_action or callback.price_action or callback.price_888_action
    )
    if button is None or (
        menu_entry and (
            button.placement != TelegramBotButton.Placement.INLINE or not button.bot.inline_buttons_visible
            or button.parent_id != callback.menu_parent_id
        )
    ) or (
        button.parent_id and menu_path(button.bot, button.parent_id, private_chat=private) is None
    ):
        return _reply(callback.chat_id, "这个按钮已失效。发送 /start 获取当前菜单。")
    if callback.price_action:
        # 刷新旧报价仅编辑原消息，不退出用户后来打开的充值输入。
        return [price_reply(callback.chat_id, callback.price_action, button.callback_text)]
    if callback.price_888_action:
        if not private:
            return []
        action = callback.price_888_action.action
        if reason := disabled_price_888_entry(button, action):
            return _reply(callback.chat_id, reason)
        if action == "back":
            replies = _module_action_replies(button, callback.sender, callback.chat, telegram_bot_id)
            return attach_children(button, replies, private_chat=True)
        reply = price_888_reply(button.bot, telegram_bot_id, callback.chat_id, action, button)
        if action == "home" and button.module == TelegramBotButton.Module.TRON_PRICE_888 and reply["reply_markup"]:
            return attach_children(button, [reply], private_chat=True)
        return [reply]
    action = _submenu_action(callback)
    if action and not submenu_action_enabled(button, action):
        return _reply(callback.chat_id, "这个二级按钮已停用，请重新打开菜单。")
    replies = _module_action_replies(button, callback.sender, callback.chat, telegram_bot_id, callback)
    returning = private and (
        (callback.account_action is not None and callback.account_action.action == "back")
        or (callback.shop_action is not None and callback.shop_action.action == "home")
    )
    if returning or (menu_entry and (private or callback.chat["type"] != "private")):
        return attach_children(button, replies, private_chat=private)
    return replies


def _keyboard_text(message: MessageUpdate) -> str | None:
    text = message.message.get("text")
    if message.private_user_id is None or message.command is not None or not isinstance(text, str):
        return None
    return text if 1 <= len(text) <= 64 and not text.startswith("/") else None


def match_keyboard_button(message: MessageUpdate, bot: TelegramBot) -> TelegramBotButton | None:
    """按原文查一次按键，供私聊分流和执行复用。"""
    text = _keyboard_text(message)
    if text is None:
        return None
    return TelegramBotButton.objects.select_related("bot").filter(
        bot_id=bot.pk, bot__enabled=True, bot__reply_keyboard_visible=True,
        placement=TelegramBotButton.Placement.KEYBOARD, enabled=True, text=text,
    ).first()


def keyboard_button_replies(
    message: MessageUpdate, bot: TelegramBot, telegram_bot_id: int, button: TelegramBotButton | None,
) -> list[Reply] | None:
    """在有效私聊中执行底部键盘动作。"""
    text = _keyboard_text(message)
    user_id = message.private_user_id
    if user_id is None or text is None:
        return None
    if text == TelegramBotButton.BACK_TEXT:
        if not module_enabled("buttons"):
            return _reply(user_id, DISABLED_PROMPT)
        current = keyboard_parent(bot, user_id)
        if current:
            source = TelegramBot.objects.filter(pk=bot.pk, enabled=True).first()
            if not source:
                return None
            return go_back(source, current, message.sender, message.chat, telegram_bot_id, _private_menu)
    if button is None:
        if bot.enabled and (action := PRICE_888_KEYWORDS.get(message.text)):
            if not module_enabled("price_888"):
                return _reply(user_id, DISABLED_PROMPT)
            return [price_888_reply(bot, telegram_bot_id, user_id, action)]
        keyword = price_keyword(user_id, message.text) if bot.enabled else None
        if keyword:
            return [keyword] if module_enabled("usdt_price") else _reply(user_id, DISABLED_PROMPT)
        return None
    if not button_enabled(button.module):
        return _reply(user_id, DISABLED_PROMPT)
    if button.parent_id and (
        keyboard_parent(button.bot, user_id) != button.parent_id
        or menu_path(button.bot, button.parent_id, private_chat=True) is None
    ):
        return _reply(user_id, "这个按钮已失效。发送 /start 获取当前菜单。")
    if button.module:
        replies = _module_action_replies(button, message.sender, message.chat, telegram_bot_id)
        return attach_children(button, replies, private_chat=True)
    return _reply(user_id, button.url, entry=button)


def _module_action_replies(
    button: TelegramBotButton, sender: dict[str, Any], chat: dict[str, Any], telegram_bot_id: int,
    callback: ButtonCallback | None = None,
) -> list[Reply]:
    source = button.bot
    chat_id = chat["id"]
    private_chat = chat["type"] == "private" and chat_id == sender["id"]
    account_action = callback.account_action if callback else None
    identified = is_valid_update_id(telegram_bot_id)
    # 旧欢迎按钮失效时不能将点击视为切换菜单，避免取消其他业务草稿。
    if button.module == TelegramBotButton.Module.WELCOME and not welcome_enabled(source):
        return _reply(chat_id, "欢迎消息已停用。")
    if private_chat and identified:
        # 返回菜单或切换功能即退出充值输入，和消息处理、其他草稿按同一用户串行。
        if callback:
            TelegramUser.objects.select_for_update().filter(telegram_id=chat_id).exists()
        recharge_drafts(source.pk, telegram_bot_id, chat_id).delete()
    if button.module in {TelegramBotButton.Module.MENU, TelegramBotButton.Module.PRESET}:
        return _reply(chat_id, button.text)
    if button.module in ID_MODULES:
        return [id_button_reply(button, sender["id"], chat)]
    if button.module == TelegramBotButton.Module.USDT_PRICE:
        return [price_reply(chat_id, PriceQuery(button_id=button.pk), button.callback_text)]
    if button.module == TelegramBotButton.Module.WELCOME:
        welcome = render_welcome(source.welcome_message, sender, chat)
        return _reply(chat_id, welcome, build_welcome_markup(source, private_chat=private_chat), entry=button)

    if not private_chat:
        return _reply(chat_id, "请在机器人私聊中使用此功能。")
    if button.module == TelegramBotButton.Module.NOTIFICATIONS:
        from botcore.private_notices.switches import switches_reply

        return [with_callback_text(button, switches_reply(source, telegram_bot_id, chat_id))]
    if button.module == TelegramBotButton.Module.TRON_MONITOR or button.module in MONITOR_SHORTCUTS:
        return _monitor_menu_replies(button, telegram_bot_id, chat_id, callback)
    if price_entry := PRICE_888_SHORTCUTS.get(button.module):
        # 和打开 888 菜单一样退出之前的监听输入，避免下条数字进入旧操作。
        subscription_callback_replies(button, telegram_bot_id, chat_id, "price_888", None)
        reply = price_888_reply(source, telegram_bot_id, chat_id, price_entry, button)
        if price_entry == "rate":
            # 回执先保存文案模板，实际汇率及其实体在事务外合并。
            reply["text"] = button.callback_text
        elif reply["text"] != MISSING_IDENTITY:
            reply = with_callback_text(button, reply)
        return [reply]
    if account_action and account_action.action == "back":
        account_action = None
    if account_action or button.module in {
        TelegramBotButton.Module.RECHARGE, TelegramBotButton.Module.BALANCE, TelegramBotButton.Module.ORDERS,
    }:
        if not identified:
            return _reply(chat_id, MISSING_IDENTITY)
        owner = ShopOwner(source.pk, telegram_bot_id, chat_id)
        if isinstance(account_action, OrderCallback) or button.module == TelegramBotButton.Module.ORDERS:
            reply = order_menu_reply(owner, button, account_action)
            return [with_callback_text(button, reply) if account_action is None else reply]
        return [wallet_menu_reply(owner, button, account_action)]
    if button.module == TelegramBotButton.Module.SHOP and callback and callback.shop_action:
        return [shop_menu_reply(button, telegram_bot_id, chat_id, callback.shop_action)]
    if button.module == TelegramBotButton.Module.CLONE:
        if not source.clone_enabled:
            return _reply(chat_id, "该机器人已停用克隆功能。")
        if callback and callback.confirmation:
            if not constant_time_compare(callback.confirmation, _clone_signature(button, chat_id)):
                return _reply(chat_id, "克隆确认无效，请重新点击机器人克隆按钮。")
            if not _create_module_clone(source, chat_id):
                return _reply(chat_id, "你已创建过这个机器人的副本。")
            return _reply(chat_id, "机器人副本已创建，默认停用。请联系管理员配置令牌和启用副本。")
    return _private_menu(button, sender, telegram_bot_id)


def _private_menu(
    button: TelegramBotButton, sender: dict[str, Any], telegram_bot_id: int,
) -> list[Reply]:
    """只渲染可重复打开的预设。返回输入或操作类入口时只显示名称及其配置的子项。"""
    source = button.bot
    chat_id = sender["id"]
    if button.module == TelegramBotButton.Module.TRON_MONITOR:
        return _monitor_home(button, chat_id)
    if button.module == TelegramBotButton.Module.TRON_PRICE_888:
        return [with_callback_text(button, price_888_home(chat_id, button))]
    if button.module == TelegramBotButton.Module.PROFILE:
        rows = render_submenu(button, {
            "home": wallet_key(button, "我的钱包", "home")["callback_data"],
            "deposit": wallet_key(button, "充值", "deposit")["callback_data"],
            "ledger": wallet_key(button, "余额明细", "ledger", 1)["callback_data"],
            "orders": order_key(button)["callback_data"],
        }) if is_valid_update_id(telegram_bot_id) else []
        return _reply(chat_id, profile_text(source, telegram_bot_id, sender),
                      {"inline_keyboard": rows} if rows else None, entry=button)
    if button.module == TelegramBotButton.Module.SHOP:
        return [shop_menu_reply(button, telegram_bot_id, chat_id, None)]
    if button.module == TelegramBotButton.Module.CLONE:
        signature = _clone_signature(button, chat_id)
        callback_data = f"module:{button.pk}:{button.module}:confirm:{signature}"
        return _reply(chat_id, "确认创建一个默认停用的机器人副本？", {
            "inline_keyboard": render_submenu(button, {"confirm": callback_data}),
        }, entry=button)
    return _reply(chat_id, button.text)


def monitor_address_reply(
    raw_text: str,
    bot: TelegramBot,
    chat_type: str,
    *,
    telegram_bot_id: int = 0,
    telegram_user_id: int | None = None,
) -> str:
    """只读查询用户明确输入的 TRON 地址的监控余额。"""
    if chat_type != "private":
        return "请在机器人私聊中查询地址监控。"
    if not any(private_module_entries(bot.pk, module=TelegramBotButton.Module.TRON_MONITOR)):
        return "此机器人未启用地址监控查询。"

    arguments = raw_text.split(maxsplit=1)
    if len(arguments) < 2:
        return MONITOR_PROMPT
    address = arguments[1].strip()
    if not is_valid_tron_address(address):
        return "请输入有效的 TRON 地址，格式为 /monitor TRON地址。"

    visible = Q(admin_managed=True)
    if is_valid_update_id(telegram_bot_id) and is_valid_update_id(telegram_user_id):
        owned_subscriptions = TronSubscription.objects.filter(
            address_id=OuterRef("pk"), bot=bot, telegram_bot_id=telegram_bot_id,
            user__telegram_id=telegram_user_id,
        )
        visible |= Q(Exists(owned_subscriptions))
    snapshot = TronAddress.objects.filter(visible, address=address, enabled=True).values(
        "status", "balance_sun", "usdt_balance_sun", "last_checked_at",
    ).first()
    if snapshot is None:
        return "该地址目前没有可查询的监控记录。"
    if snapshot["status"] != TronAddress.Status.OK or snapshot["last_checked_at"] is None:
        return "该地址当前暂无可用的监控快照。"
    balance = Decimal(snapshot["balance_sun"]).scaleb(-6)
    usdt_balance = Decimal(snapshot["usdt_balance_sun"]).scaleb(-6)
    checked_at = timezone.localtime(snapshot["last_checked_at"]).strftime("%Y-%m-%d %H:%M:%S %z")
    return f"监控地址：{address}\nTRX：{balance:f}\nUSDT：{usdt_balance:f}\n快照时间：{checked_at}"
