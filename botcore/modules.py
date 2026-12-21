"""按数据库中的独立开关计算各模块实际可用状态。"""

import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from django.db import IntegrityError, transaction

from botcore.models import ModuleSwitch


@dataclass(frozen=True)
class Module:
    label: str
    group: str
    description: str
    requires: tuple[str, ...] = ()
    default: bool = True


ACCOUNT_LOGIN_MODULE = "telegram_account_network"

MODULES = {
    "telegram": Module("机器人管理与轮询", "Telegram", "暂停所有机器人的消息收取与 Bot API 投递，保留每台机器人的启停设置。"),
    "accounts": Module("Telegram 账号", "Telegram", "关闭个人账号管理及账号网络功能。"),
    ACCOUNT_LOGIN_MODULE: Module(
        "Telegram 账号登录与会话检查", "Telegram",
        "允许从后台手动发送验证码、提交登录步骤和检查会话，不会启动个人账号后台监听。",
        ("accounts",), default=False,
    ),
    "buttons": Module("按钮设置", "Telegram", "停用自定义按钮和键盘入口，保留排版。", ("telegram",)),
    "directory": Module("用户与群组", "Telegram", "停止用户资料、群组和发言统计采集。私聊业务仍保留必要的用户编号。"),
    "welcome": Module("欢迎消息", "Telegram", "暂停首次欢迎和 /start 欢迎消息。", ("telegram",)),
    "clone": Module("机器人克隆", "Telegram", "停止通过后台或机器人创建克隆。", ("telegram",)),
    "id_query": Module("ID 查询", "Telegram", "停用用户、群组和频道 ID 查询。", ("telegram",)),
    "broadcasts": Module("消息群发", "Telegram", "暂停后台群发和待发消息，保留已确认的私聊关系与进度。", ("telegram",)),
    "support": Module("私聊客服", "Telegram", "暂停私聊客服转发、回复和客服接收者配置。", ("telegram",)),
    "profile": Module("个人中心", "Telegram", "停用个人中心及余额明细入口。"),
    "private_notices": Module("私聊通知", "通知", "暂停秘书模式私聊消息的接收和第三方投递。"),
    "notifications": Module("通知管理", "通知", "停用机器人内的通知偏好设置，已保存偏好继续生效。"),
    "bark": Module("Bark 通知", "通知", "暂停 Bark 设备管理、监听和投递。"),
    "tron": Module("TRON 地址监控", "监控与行情", "暂停扫块、资源采样、链上查询、监控提醒和充值核验。积压超过 50 块时可能漏单，恢复后请人工核对。"),
    "price_888": Module("+888 价格监听", "监控与行情", "暂停号码行情、汇率查询及到价提醒。"),
    "usdt_price": Module("实时 U 价", "监控与行情", "停止查询 C2C 参考价格。"),
    "commerce": Module("商城与订单系统", "商城", "暂停商城交易、充值核验和订单管理。暂停期间的充值可能漏单，恢复后请人工核对。"),
    "products": Module("商品管理", "商城", "暂停商品维护、商品展示和购买。", ("commerce",)),
    "subscriptions": Module("商品订阅", "商城", "暂停订阅购买和查询，已购期限仍按原时间计算。", ("commerce",)),
    "orders": Module("商城订单", "商城", "暂停商城订单查询及处理。", ("commerce",)),
    "recharge": Module("充值管理", "商城", "控制站内充值码和充值业务。链上充值另需 TRON 扫块及到账核验。暂停期间可能漏单，恢复后请人工核对。", ("commerce",)),
    "order_center": Module("订单中心", "商城", "关闭跨订单类型的汇总页面和接口。", ("commerce",)),
    "lightsail": Module("AWS 光帆", "云服务", "关闭后保留加密凭据，云端实例继续运行和计费。仅登录的员工超级管理员可管理。", default=False),
    "dashboard": Module("运行总览", "系统", "关闭后台首页统计。"),
    "settings": Module("运行设置", "系统", "关闭运行配置和数据库连接编辑，保留已有配置。"),
    "logs": Module("日志管理", "系统", "暂停后台操作日志记录和常规扫块进度日志，保留异常报告及旧记录。"),
    "releases": Module("版本管理", "系统", "停止查询或提交托管版本切换，已提交的任务仍会继续。"),
}


def account_network_from_environment() -> bool:
    return os.environ.get("ENABLE_TELEGRAM_ACCOUNT_NETWORK") == "1"


def _configured(rows, key):
    if key in rows:
        return rows[key].enabled
    # 兼容已有部署。管理员首次保存后，手动登录不再继承后台进程的网络设置。
    if key == ACCOUNT_LOGIN_MODULE:
        return account_network_from_environment()
    return MODULES[key].default


def _disabled(rows):
    off = {key for key in MODULES if not _configured(rows, key)}
    while True:
        blocked = {key for key, spec in MODULES.items() if not off.isdisjoint(spec.requires)}
        if blocked <= off:
            return frozenset(off)
        off.update(blocked)


_snapshot = ContextVar("module_switches", default=None)


def disabled_modules() -> frozenset[str]:
    snapshot = _snapshot.get()
    return snapshot if snapshot is not None else _disabled(ModuleSwitch.objects.in_bulk())


@contextmanager
def module_snapshot():
    """一次更新内统一读取开关，下一次更新重新查询。"""
    token = _snapshot.set(disabled_modules())
    try:
        yield
    finally:
        _snapshot.reset(token)


def module_enabled(*keys: str) -> bool:
    return all(key in MODULES for key in keys) and disabled_modules().isdisjoint(keys)


def module_states() -> list[dict]:
    rows = ModuleSwitch.objects.in_bulk()
    disabled = _disabled(rows)
    return [
        {
            "key": key, "label": spec.label, "group": spec.group, "description": spec.description,
            "requires": list(spec.requires), "effective": key not in disabled,
            "enabled": _configured(rows, key),
            "version": rows[key].version if key in rows else 0,
        }
        for key, spec in MODULES.items()
    ]


def set_module(key: str, *, enabled: bool, version: int) -> bool:
    """按旧版本原子写入，两个管理员同时保存时只允许一方成功。"""
    if key not in MODULES:
        raise KeyError(key)
    if version:
        return bool(ModuleSwitch.objects.filter(pk=key, version=version).update(enabled=enabled, version=version + 1))
    try:
        with transaction.atomic():
            ModuleSwitch.objects.create(key=key, enabled=enabled)
    except IntegrityError:
        return False
    return True
