"""消费扫块产生的候选事件，独立处理查链重试与商城事务。"""

from collections.abc import Callable
from http.client import HTTPException
from time import monotonic

from django.db import DatabaseError
from django.utils import timezone

from botcore.commerce.auto_recharge import credit_confirmed_recharge
from botcore.commerce.chain_receipts import due_recharge_checks, finish_recharge_check, retry_recharge_check
from botcore.commerce.services import ShopError
from botcore.tron.confirmed_receipts import ConfirmedReceiptProvider, UnmatchedReceipt, verify_confirmed_receipt
from botcore.tron.providers import TronRateLimited
from botcore.tron.redis_store import TronRedisStore

_BATCH_SIZE = 10
_BATCH_SECONDS = 8


def process_recharge_checks(
    provider: ConfirmedReceiptProvider, store: TronRedisStore, *, should_stop: Callable[[], bool] | None = None,
) -> dict[str, int]:
    """不占用数据库锁等待节点。先完成 SQL 提交，再从 Redis 确认，交界处中断可重放。"""
    counts = {"credited": 0, "deferred": 0, "failed": 0, "skipped": 0}
    events = due_recharge_checks(store, now=timezone.now(), limit=_BATCH_SIZE)
    deadline = monotonic() + _BATCH_SECONDS
    for event in events:
        if (should_stop and should_stop()) or monotonic() >= deadline:
            break
        identifier = event["id"]
        try:
            receipt = verify_confirmed_receipt(provider, event, deadline=deadline)
            # 查询期间关闭模块时原样保留候选，重新启用后再次核验。
            if should_stop and should_stop():
                break
            if receipt is None:
                retry_recharge_check(store, identifier, now=timezone.now(), pending=True)
                counts["deferred"] += 1
                continue
            order = credit_confirmed_recharge(receipt)
        except UnmatchedReceipt:
            # 节点已明确证实失败或不符，保留原始观测，不再核对该事件。
            order = None
        except (DatabaseError, ShopError, HTTPException, OSError, ValueError) as error:
            retry_recharge_check(store, identifier, now=timezone.now())
            counts["failed"] += 1
            if isinstance(error, TronRateLimited):
                # 同一节点的其他请求也会被限流，保留尚未尝试的任务。
                break
            continue
        finish_recharge_check(store, identifier)
        counts["credited" if order else "skipped"] += 1
    return counts
