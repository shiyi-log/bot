"""消费扫块产生的候选事件，独立处理查链重试与商城事务。"""

from collections.abc import Callable
from http.client import HTTPException
from time import monotonic

from django.db import DatabaseError
from django.utils import timezone

from botcore.commerce.auto_recharge import credit_confirmed_recharge
from botcore.commerce.chain_receipts import (
    begin_recharge_check,
    clear_recharge_check_error,
    due_recharge_checks,
    finish_recharge_check,
    recharge_check_claim_is_active,
    retry_recharge_check,
    set_recharge_check_error,
)
from botcore.commerce.services import ShopError
from botcore.tron.confirmed_receipts import ConfirmedReceiptProvider, UnmatchedReceipt, verify_confirmed_receipt
from botcore.tron.providers import TronRateLimited
from botcore.tron.redis_store import TronRedisStore, TronRedisUnavailable

_BATCH_SIZE = 10
_BATCH_SECONDS = 8


class _RechargeClaimLost(Exception):
    """本轮已经失去入账资格。"""


def process_recharge_checks(
    provider: ConfirmedReceiptProvider, store: TronRedisStore, *, should_stop: Callable[[], bool] | None = None,
    on_lookup_error: Callable[[Exception], None] | None = None,
) -> dict[str, int]:
    """不占用数据库锁等待节点。先完成 SQL 提交，再从 Redis 确认，交界处中断可重放。"""
    counts = {"credited": 0, "deferred": 0, "failed": 0, "skipped": 0}
    events = due_recharge_checks(store, now=timezone.now(), limit=_BATCH_SIZE)
    deadline = monotonic() + _BATCH_SECONDS
    for event in events:
        if (should_stop and should_stop()) or monotonic() >= deadline:
            break
        identifier = event["id"]
        # 短暂在途状态不阻断开单，进程异常退出后由超时恢复阻断。
        token = begin_recharge_check(store, identifier)
        if token is None:
            counts["skipped"] += 1
            continue
        unmatched = False
        try:
            receipt = verify_confirmed_receipt(provider, event, deadline=deadline)
        except (KeyboardInterrupt, SystemExit):
            set_recharge_check_error(store, identifier, True, token)
            raise
        except UnmatchedReceipt:
            receipt = None
            unmatched = True
        except (DatabaseError, HTTPException, OSError, ValueError) as error:
            # 先持久化查询错误，心跳写入失败后仍可从 Redis 阻断开单。
            retry_recharge_check(store, identifier, now=timezone.now(), check_path_error=True, token=token)
            if on_lookup_error is not None:
                try:
                    on_lookup_error(error)
                except DatabaseError:
                    # 保留原异常的限流分类和批次中止行为。
                    pass
            counts["failed"] += 1
            if isinstance(error, TronRateLimited):
                break
            continue

        # 配置切换时只释放本轮领取，原候选与故障状态由新配置复核。
        if should_stop and should_stop():
            clear_recharge_check_error(store, identifier, token, release=True)
            break
        if not recharge_check_claim_is_active(store, identifier, token):
            counts["skipped"] += 1
            continue
        if receipt is None and not unmatched:
            retry_recharge_check(
                store, identifier, now=timezone.now(), pending=True, check_path_error=False, token=token,
            )
            counts["deferred"] += 1
            continue

        def require_active_claim() -> None:
            if not recharge_check_claim_is_active(store, identifier, token):
                raise _RechargeClaimLost

        order = None
        if receipt is not None:
            try:
                order = credit_confirmed_recharge(receipt, before_commit=require_active_claim)
            except _RechargeClaimLost:
                # 订单、流水、余额和通知与本轮入账一起回滚。
                counts["skipped"] += 1
                continue
            except (DatabaseError, ShopError, HTTPException, OSError, ValueError):
                retry_recharge_check(store, identifier, now=timezone.now(), token=token)
                counts["failed"] += 1
                continue
        try:
            # 明确不匹配或 SQL 已提交时，同一 Redis 事务清除任务和故障。
            finish_recharge_check(store, identifier, token)
        except TronRedisUnavailable:
            # 提交确认丢失时释放本地领取状态，下一轮可立即重放任务。
            try:
                clear_recharge_check_error(store, identifier, token, release=True)
            except TronRedisUnavailable:
                pass
            raise
        counts["credited" if order else "skipped"] += 1
    return counts
