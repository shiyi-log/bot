"""Bark 投递共用的设备检查、失败分类与重试预算。"""

from collections.abc import Callable
from datetime import timedelta

from django.db.models import F

from botcore.crypto import decrypt_text
from botcore.models import BarkBinding
from botcore.network import network_enabled
from botcore.services.bark import BarkError, send_bark


RETRY_DELAYS = (30, 120, 300)
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
LEASE_TIME = timedelta(seconds=60)
BATCH_SIZE = 20


def active_bindings():
    return BarkBinding.objects.filter(
        enabled=True, bot__enabled=True, telegram_bot_id=F("bot__telegram_id"),
        user__is_active=True, user__is_bot=False, user__telegram_id__gt=0,
    )


def deliver(
    binding: BarkBinding, *, title: str, body: str, group: str,
    attempts: int, send: Callable = send_bark,
) -> str:
    key = decrypt_text(binding.device_key)
    if not key:
        return "cancelled"
    # 领取租约后再次核对许可。关闭发生在真实请求前时保留任务，恢复后继续投递。
    if not network_enabled("bark"):
        return "skipped"
    try:
        send(device_key=key, title=title, body=body, group=group)
    except BarkError as error:
        if error.retryable and attempts < MAX_ATTEMPTS:
            return "retried"
        return "failed"
    return "sent"
