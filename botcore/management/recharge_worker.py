"""让充值核对独立于普通订阅的扫块进度，共用已验证的节点配置和限流状态。"""

from threading import Event, Thread
from time import monotonic

from django.core.management.base import CommandError
from django.db import close_old_connections, connections

from botcore.commerce.auto_recharge import expire_recharge_orders
from botcore.commerce.recharge_checks import process_recharge_checks
from botcore.modules import module_enabled
from botcore.runtime_logging import RuntimeEventSink, RuntimeWarningLimiter, runtime_error_fields
from botcore.tron.providers import TronGridProvider
from botcore.tron.recharge_sweep import sweep_recharge_blocks
from botcore.tron.redis_store import TronRedisStore


class RechargeWorker:
    """每个扫块进程最多一个核对线程。跨进程重放由 Redis 事务和 SQL 订单锁处理。"""

    def __init__(self, event: RuntimeEventSink):
        self.event = event
        self.warnings = RuntimeWarningLimiter()
        self.stop = Event()
        self.thread = None
        self.next_expiry = 0.0

    def start(self, provider: TronGridProvider, store: TronRedisStore) -> None:
        self.close()
        self.stop.clear()
        self.thread = Thread(target=self._run, name="recharge-checks", args=(provider, store))
        self.thread.start()

    def close(self) -> None:
        if self.thread is not None:
            self.stop.set()
            self.thread.join()
            self.thread = None

    def _run(self, provider: TronGridProvider, store: TronRedisStore) -> None:
        try:
            while not self.stop.is_set():
                try:
                    close_old_connections()
                    progress = self.tick(provider, store)
                except Exception as error:
                    if self.warnings.permits("recharge"):
                        self.event(
                            "WARNING", "tron.recharge_retry", "充值核对中断，将自动重试。",
                            **runtime_error_fields(error),
                        )
                    progress = False
                self.stop.wait(1 if progress else 3)
        finally:
            connections.close_all()

    def _paused(self) -> bool:
        # 核对线程独立于主扫块，节点限流期间也应及时响应模块开关。
        return self.stop.is_set() or not module_enabled("recharge")

    def tick(self, provider: TronGridProvider, store: TronRedisStore, *, once: bool = False) -> bool:
        if self._paused():
            return False
        failure = None
        progress = 0
        if hasattr(provider, "get_solid_block"):
            try:
                progress = sweep_recharge_blocks(provider, store, should_stop=self._paused)
            except Exception as error:
                # 补扫失败时仍要消费普通扫块已提交的候选，且不能让单个节点故障阻塞普通订阅。
                failure = error
                if not once and self.warnings.permits("sweep"):
                    self.event(
                        "WARNING", "tron.recharge_sweep_retry", "固化区块补扫失败，将从原位置继续。",
                        **runtime_error_fields(error),
                    )
        if self._paused():
            return False
        try:
            checks = process_recharge_checks(provider, store, should_stop=self._paused)
            if checks["credited"] or checks["skipped"]:
                self.event("INFO", "tron.recharge_checked", "充值核对完成。", **checks)
            if checks["failed"] and self.warnings.permits("check"):
                self.event(
                    "WARNING", "tron.recharge_retry", "部分充值核对失败，已保留任务自动重试。",
                    retried=checks["failed"],
                )
            if monotonic() >= self.next_expiry and not self._paused():
                expire_recharge_orders()
                self.next_expiry = monotonic() + 30
        except Exception:
            if not once:
                raise
            raise CommandError("充值核对暂时不可用，任务保留待重试。") from None
        if once and failure is not None:
            raise CommandError("充值固化区块补扫失败，已保留扫块进度。") from None
        return bool(progress)
