"""机器人私聊和后台共用的地址监听参数。"""

import re
from decimal import Decimal

from django.utils import timezone

from botcore.commerce.services import format_sun
from botcore.models import TronSubscription


LISTEN_FIELDS = {"transfer": "transfer_started_at", "resource": "resource_started_at"}
METRICS = {
    "usdt": ("USDT 转账", "usdt_threshold_sun"),
    "trx": ("TRX 转账", "trx_threshold_sun"),
    "energy": ("能量变化", "energy_threshold"),
    "bandwidth": ("带宽变化", "bandwidth_threshold"),
}
MAX_THRESHOLD = 2**63 - 1
_AMOUNT_PATTERN = re.compile(r"(?:[0-9]{1,19}(?:\.[0-9]{0,6})?|\.[0-9]{1,6})")
_RESOURCE_PATTERN = re.compile(r"[0-9]{1,19}")
_AMOUNT_METRICS = {"trx", "usdt"}


def parse_threshold(metric: str, value: str) -> int:
    """金额按整币输入，精确换算为最小单位。资源变化允许零阈值。"""
    if metric not in METRICS or not isinstance(value, str):
        raise ValueError("监听阈值无效。")
    if metric in _AMOUNT_METRICS:
        amount = int(Decimal(value).scaleb(6)) if _AMOUNT_PATTERN.fullmatch(value) else 0
        if not 0 < amount <= MAX_THRESHOLD:
            raise ValueError("请输入范围内的正数，最多 6 位小数。")
        return amount
    amount = int(value) if _RESOURCE_PATTERN.fullmatch(value) else -1
    if not 0 <= amount <= MAX_THRESHOLD:
        raise ValueError("请输入范围内的非负整数。")
    return amount


def threshold_text(entry: TronSubscription, metric: str) -> str:
    amount = getattr(entry, METRICS[metric][1])
    return format_sun(amount) if metric in _AMOUNT_METRICS else str(amount)


def apply_subscription_changes(entry: TronSubscription, changes: dict[str, bool | int]) -> None:
    """调用方在事务中锁定地址和订阅，传入已解析的阈值与明确的开关值。"""
    updates = {}
    for kind, field in LISTEN_FIELDS.items():
        key = f"{kind}_enabled"
        if key not in changes or changes[key] == (getattr(entry, field) is not None):
            continue
        if changes[key] and not entry.address.enabled:
            raise ValueError("该地址已由管理员停用，暂时无法恢复监听。")
        updates[field] = timezone.now() if changes[key] else None
    if "incoming_only" in changes and changes["incoming_only"] != entry.incoming_only:
        updates["incoming_only"] = changes["incoming_only"]
    for metric, (_, field) in METRICS.items():
        key = f"{metric}_threshold"
        if key in changes and changes[key] != getattr(entry, field):
            updates[field] = changes[key]
    if updates:
        for field, value in updates.items():
            setattr(entry, field, value)
        entry.save(update_fields=updates.keys())
