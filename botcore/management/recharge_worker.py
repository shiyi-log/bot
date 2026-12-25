"""让充值核对独立于普通订阅的扫块进度，共用已验证的节点配置和限流状态。"""

from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from time import monotonic

from django.core.management.base import CommandError
from django.db import DatabaseError, close_old_connections, connections
from django.db.models import F

from botcore.commerce.auto_recharge import expire_recharge_orders
from botcore.commerce.chain_receipts import (
    clear_recharge_sweep_failure,
    has_unresolved_recharge_check_errors,
    mark_recharge_sweep_failure,
    recharge_sweep_failure_state,
)
from botcore.commerce.recharge_checks import process_recharge_checks
from botcore.commerce.recharges import ShopReceivingAddress
from botcore.modules import module_enabled
from botcore.network import network_enabled
from botcore.network_health import generation, pulse
from botcore.runtime_logging import RuntimeEventSink, RuntimeWarningLimiter, runtime_error_fields
from botcore.tron.providers import TronGridProvider, TronRateLimited, solid_block_number
from botcore.tron.recharge_sweep import sweep_recharge_blocks
from botcore.tron.redis_store import TronRedisStore, TronRedisUnavailable


class RechargeWorker:
    """每个扫块进程最多一个核对线程。跨进程重放由 Redis 事务和 SQL 订单锁处理。"""

    def __init__(self, event: RuntimeEventSink):
        self.event = event
        self.warnings = RuntimeWarningLimiter()
        self.stop = Event()
        self.thread = None
        self.next_expiry = 0.0
        self.revision = None
        self.probe_at = 0.0

    def start(self, provider: TronGridProvider, store: TronRedisStore, *, revision: str) -> None:
        self.close()
        self.stop.clear()
        self.revision = revision
        self.probe_at = 0.0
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
                    self._failed(error)
                    if self.warnings.permits("recharge"):
                        self.event(
                            "WARNING", "tron.recharge_retry", "充值核对中断，将自动重试。",
                            **runtime_error_fields(error),
                        )
                    progress = False
                self.stop.wait(1 if progress else 3)
        finally:
            pulse("recharge", state="stopped", generation=self.revision)
            connections.close_all()

    def _paused(self) -> bool:
        # 核对线程独立于主扫块，节点限流期间也应及时响应模块开关。
        return (
            self.stop.is_set() or not network_enabled("tron") or not module_enabled("tron", "recharge")
            or (self.revision is not None and generation("recharge") != self.revision)
        )

    def _failed(self, error: Exception | None) -> None:
        # 失效后不沿用本轮启动时的健康证明，恢复必须再次看到可验证的固化区块。
        self.probe_at = 0.0
        if isinstance(error, TronRateLimited):
            reason = "rate_limited"
        elif isinstance(error, TronRedisUnavailable):
            reason = "redis_unavailable"
        elif isinstance(error, DatabaseError):
            reason = "database_error"
        else:
            reason = "upstream_error"
        pulse("recharge", state="error", reason=reason, generation=self.revision)

    def _ready(
        self,
        provider: TronGridProvider,
        store: TronRedisStore,
        progress: int,
        *,
        sweep_observation: tuple[bool, str | None] | None = None,
    ) -> None:
        # 没有待到账订单时补扫会跳过取块。此时用低频只读探测确认固化接口及主网，
        # 不能让一个只响应普通区块请求的节点通过首次开单检查。
        # 有明确失败且尚未成功重试的回执查询时，区块头可读不足以恢复充值。
        # 状态保存在持久 Redis，因此进程重启后仍会保守阻止恢复。
        if has_unresolved_recharge_check_errors(store):
            pulse("recharge", state="error", reason="upstream_error", generation=self.revision)
            return
        if not ShopReceivingAddress.objects.filter(
            enabled=True, bot__enabled=True, telegram_bot_id=F("bot__telegram_id"),
        ).exists():
            self.probe_at = 0.0
            pulse("recharge", state="waiting", reason="no_addresses", generation=self.revision)
            return
        # 补扫历史区块时也要验证当前固化链头，不能让旧链头把新充值误报为可用。
        now = monotonic()
        current_sweep_failed, _ = recharge_sweep_failure_state(store, self.revision)
        observed_sweep_failed, observed_sweep_token = (
            sweep_observation
            if sweep_observation is not None
            else (current_sweep_failed, None)
        )
        if now >= self.probe_at or current_sweep_failed:
            head = provider.get_solid_block(None, deadline=now + 5)
            solid_block_number(head)
            timestamp = head["block_header"]["raw_data"]["timestamp"]
            head_time = datetime.fromtimestamp(timestamp / 1000, tz=UTC)
            wall_now = datetime.now(tz=UTC)
            if head_time < wall_now - timedelta(minutes=10):
                pulse("recharge", state="error", reason="upstream_error", generation=self.revision)
                return
            if head_time > wall_now + timedelta(minutes=2):
                pulse("recharge", state="error", reason="upstream_error", generation=self.revision)
                return
            self.probe_at = now + 30
            if observed_sweep_failed and observed_sweep_token is not None:
                # 只清除补扫开始前观察到的故障。补扫期间新写入的标记不能
                # 被本轮成功探测误清除，避免历史补扫仍未完成时恢复开单。
                clear_recharge_sweep_failure(store, self.revision, observed_sweep_token)
        remaining_sweep_failed, _ = recharge_sweep_failure_state(store, self.revision)
        if remaining_sweep_failed:
            pulse("recharge", state="error", reason="upstream_error", generation=self.revision)
            return
        pulse("recharge", generation=self.revision)

    def tick(self, provider: TronGridProvider, store: TronRedisStore, *, once: bool = False) -> bool:
        if self._paused():
            if not once and self.revision is not None:
                pulse("recharge", state="waiting", reason="module_disabled", generation=self.revision)
            return False
        failure = None
        lookup_failure = None
        report_failure = self._failed if not once and self.revision is not None else None

        def report_lookup_failure(error: Exception) -> None:
            nonlocal lookup_failure
            if lookup_failure is None or isinstance(error, (TronRateLimited, DatabaseError)):
                lookup_failure = error
            self._failed(lookup_failure)

        progress = 0
        sweep_observation = None
        if self.revision is not None:
            sweep_observation = recharge_sweep_failure_state(store, self.revision)
        if hasattr(provider, "get_solid_block"):
            try:
                progress = sweep_recharge_blocks(provider, store, should_stop=self._paused)
            except Exception as error:
                # 补扫失败时仍要消费普通扫块已提交的候选，且不能让单个节点故障阻塞普通订阅。
                failure = error
                if report_failure is not None:
                    # 先撤销当前轮次的健康证明，即使持久化补扫故障时 Redis 暂时不可用，
                    # 也不能让旧的 running 心跳继续放行充值。
                    try:
                        report_failure(error)
                    except Exception as heartbeat_error:
                        failure = heartbeat_error
                if self.revision is not None:
                    try:
                        mark_recharge_sweep_failure(store, self.revision, type(error).__name__)
                    except TronRedisUnavailable as marker_error:
                        # 故障标记写入失败时仍消费已有候选，并保留更保守的 Redis 故障状态。
                        failure = marker_error
                        if report_failure is not None:
                            try:
                                report_failure(marker_error)
                            except Exception as heartbeat_error:
                                failure = heartbeat_error
                if not once and self.warnings.permits("sweep"):
                    self.event(
                        "WARNING", "tron.recharge_sweep_retry", "固化区块补扫失败，将从原位置继续。",
                        **runtime_error_fields(error),
                    )
        if self._paused():
            return False
        try:
            checks = process_recharge_checks(
                provider, store, should_stop=self._paused,
                on_lookup_error=report_lookup_failure if report_failure is not None else None,
            )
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
        if not once and self.revision is not None and not self._paused():
            if failure is not None or checks["failed"]:
                # 存储故障仍优先报告，普通补扫失败不覆盖回执的明确分类。
                if lookup_failure is not None and not isinstance(
                    failure, (TronRedisUnavailable, DatabaseError, TronRateLimited),
                ):
                    failure = lookup_failure
                self._failed(failure)
            else:
                self._ready(
                    provider, store, progress, sweep_observation=sweep_observation,
                )
        return bool(progress)
