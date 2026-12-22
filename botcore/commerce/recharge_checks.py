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
    retry_recharge_check,
    set_recharge_check_error,
)
from botcore.commerce.services import ShopError
from botcore.tron.confirmed_receipts import ConfirmedReceiptProvider, UnmatchedReceipt, verify_confirmed_receipt
from botcore.tron.providers import TronRateLimited
from botcore.tron.redis_store import TronRedisStore, TronRedisUnavailable

_BATCH_SIZE = 10
_BATCH_SECONDS = 8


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
        try:
            # 记录短暂在途状态。正常查询不阻断开单，进程异常退出后由超时恢复阻断。
            token = begin_recharge_check(store, identifier)
            if token is None:
                counts["skipped"] += 1
                continue
            try:
                receipt = verify_confirmed_receipt(provider, event, deadline=deadline)
            except (KeyboardInterrupt, SystemExit):
                # KeyboardInterrupt/SystemExit 等异常退出必须立即固化为阻断状态。
                set_recharge_check_error(store, identifier, True, token)
                raise
            except UnmatchedReceipt:
                # 配置在查询期间失效时，旧 provider 的明确不匹配结果也不能
                # 清除当前配置仍需处理的故障或删除候选任务。
                if should_stop and should_stop():
                    clear_recharge_check_error(store, identifier, token, release=True)
                    break
                clear_recharge_check_error(store, identifier, token)
                raise
            except (DatabaseError, HTTPException, OSError, ValueError) as error:
                # 先撤销上一轮的可用状态，避免退避落库和同批后续查询期间继续开单。
                retry_recharge_check(
                    store, identifier, now=timezone.now(), check_path_error=True, token=token,
                )
                # 查询故障必须先持久化，再上报心跳。即使心跳数据库暂时不可用，
                # 重启后的充值闸门仍能从 Redis 读取阻断标记。
                if on_lookup_error is not None:
                    try:
                        on_lookup_error(error)
                    except DatabaseError:
                        # 心跳回调失败不能覆盖原查询异常的分类，尤其不能吞掉限流
                        # 造成的批次中止信号。查询故障已经先写入 Redis。
                        pass
                counts["failed"] += 1
                if isinstance(error, TronRateLimited):
                    # 同一节点的其他请求也会被限流，保留尚未尝试的任务。
                    break
                continue
            # 查询期间关闭模块时原样保留候选，重新启用后再次核验。
            if should_stop and should_stop():
                clear_recharge_check_error(store, identifier, token, release=True)
                break
            clear_recharge_check_error(store, identifier, token)
            if receipt is None:
                # 节点查询已正常返回，只是交易尚未固化。清除之前的路径错误，保留短退避。
                retry_recharge_check(store, identifier, now=timezone.now(), pending=True, token=token)
                counts["deferred"] += 1
                continue
            order = credit_confirmed_recharge(receipt)
        except UnmatchedReceipt:
            # 节点已明确证实失败或不符，保留原始观测，不再核对该事件。
            order = None
        except (DatabaseError, ShopError, HTTPException, OSError, ValueError):
            # 本地入账失败需要重试，不能把已成功的回执查询标记为故障。
            retry_recharge_check(store, identifier, now=timezone.now(), token=token)
            counts["failed"] += 1
            continue
        try:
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
