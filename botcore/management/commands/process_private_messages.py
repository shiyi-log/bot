import os
import signal
import threading
from argparse import ArgumentParser
from collections.abc import Callable
from contextlib import nullcontext
from functools import partial
from queue import Empty, SimpleQueue
from time import monotonic

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections, connection, connections

from botcore import local_process_lock, network_health
from botcore.bot.broadcast_delivery import deliver_broadcast_batch
from botcore.bot.price_888_delivery import deliver_price_888_batch
from botcore.bot.private_support_delivery import (
    PrivateSupportDelivery,
    cleanup_expired_reply_links,
    cleanup_expired_support_tasks,
)
from botcore.bot.recharge_delivery import deliver_recharge_batch
from botcore.modules import module_enabled
from botcore.network import network_enabled
from botcore.runtime_logging import (
    RuntimeLogValue,
    RuntimeWarningLimiter,
    elapsed_ms,
    format_runtime_event,
    write_runtime_event,
)

LOG_COMPONENT = "botcore.telegram"
WORKER = "process_private_messages"
POLL_INTERVAL = 2
CLEANUP_INTERVAL = 60
LANES = {
    "relay": ("support",), "lookup": ("tron",),
    # 到账通知只对应链上充值，站内充值码不在这个队列里。
    "recharge": ("recharge", "tron"),
    "price_888": ("price_888",), "broadcast": ("broadcasts",),
}


def _delivery(lane: str) -> Callable[..., dict[str, int]]:
    if lane == "broadcast":
        return deliver_broadcast_batch
    if lane == "price_888":
        return deliver_price_888_batch
    if lane == "recharge":
        return deliver_recharge_batch
    return partial(PrivateSupportDelivery().deliver_batch, lookup_lane=lane == "lookup")


class Command(BaseCommand):
    help = "处理 Telegram 群发、私聊客服、TRON 查询、商城充值到账与 +888 地板价提醒（默认禁用网络）。"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.output_lock = threading.Lock()
        self.heartbeat_lock = threading.Lock()

    def _pulse(self, stop: threading.Event, **kwargs) -> bool:
        """串行写入 worker 心跳，停机后拒绝新的运行态写入。"""
        with self.heartbeat_lock:
            if stop.is_set() and kwargs.get("state", "running") not in {"stopped", "error"}:
                return False
            network_health.pulse(WORKER, **kwargs)
            return True

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--once", action="store_true", help="Process a bounded batch from each queue and exit.")

    def _event(self, level: str, event: str, message: str, **fields: RuntimeLogValue) -> None:
        output = self.stderr if level in {"WARNING", "ERROR"} else self.stdout
        with self.output_lock:
            write_runtime_event(output, LOG_COMPONENT, level, event, message, **fields)

    def handle(self, *args, once: bool, verbosity: int, **options) -> None:
        if not network_enabled("telegram"):
            raise CommandError(format_runtime_event(
                LOG_COMPONENT, "ERROR", "support.network_disabled",
                "Telegram 网络访问未启用。请在运行设置中开启 Telegram Bot API。",
            ))
        stop = threading.Event()
        previous_handlers = {}
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous_handlers[signum] = signal.signal(signum, lambda *_: stop.set())

        def report_lock_wait():
            self._event("WARNING", "support.lock_waiting", "同一个数据库已有私聊任务进程，正在等待接管。")

        # 本机启动器和独立常驻命令共享锁。跨主机和单次任务仍由数据库租约协调。
        local_worker = not once and not os.getenv("BOT_DEPLOY_ROOT") and local_process_lock.fcntl is not None
        lock = (
            local_process_lock.local_database_process_lock("private-support", stop, report_lock_wait)
            if local_worker else nullcontext(True)
        )
        try:
            with lock as acquired:
                if not acquired:
                    return
                self._event("INFO", "support.worker_started", "Telegram 私聊任务进程已启动。")
                if once:
                    for lane in LANES:
                        if stop.is_set():
                            break
                        self._tick(
                            _delivery(lane), lane, stop, show_empty=True, once=True, cleanup=lane == "relay",
                        )
                else:
                    self._supervise(stop, verbosity >= 2)
        except CommandError:
            raise
        except Exception as error:
            raise CommandError(format_runtime_event(
                LOG_COMPONENT, "ERROR", "support.worker_failed",
                "Telegram 私聊任务处理异常。", error_type=type(error).__name__,
            )) from None
        finally:
            for signum, handler in previous_handlers.items():
                signal.signal(signum, handler)
            self._event("INFO", "support.worker_stopped", "Telegram 私聊任务进程已停止。")

    def _supervise(self, stop: threading.Event, show_empty: bool) -> None:
        errors: SimpleQueue[str] = SimpleQueue()
        workers = []
        try:
            for lane in LANES:
                worker = threading.Thread(
                    target=self._run_lane, args=(lane, stop, show_empty, errors), name=f"private-support-{lane}",
                )
                worker.start()
                workers.append(worker)
            stop.wait()
        finally:
            with self.heartbeat_lock:
                stop.set()
                # 停止接单后可能仍需等待其它队列中的在途请求结束。
                network_health.pulse(WORKER, state="stopped")
            for worker in workers:
                worker.join()
            # 最后一个在途批次可能在上一次 stopped 心跳之后完成，退出前再次
            # 写入最终状态，避免已结束的投递进程短暂保留 running 心跳。
            with self.heartbeat_lock:
                network_health.pulse(WORKER, state="stopped")
        try:
            failure = errors.get_nowait()
        except Empty:
            return
        network_health.pulse(WORKER, state="error", reason="worker_error")
        raise CommandError(format_runtime_event(
            LOG_COMPONENT, "ERROR", "support.worker_failed", "Telegram 私聊任务工作循环异常。",
            error_type=failure,
        ))

    def _run_lane(
        self, lane: str, stop: threading.Event, show_empty: bool, errors: SimpleQueue[str],
    ) -> None:
        warnings = RuntimeWarningLimiter()
        try:
            delivery = _delivery(lane)
            next_cleanup_at = 0.0
            while not stop.is_set():
                cleanup = lane == "relay" and monotonic() >= next_cleanup_at
                try:
                    self._tick(delivery, lane, stop, show_empty=show_empty, cleanup=cleanup)
                    if cleanup:
                        next_cleanup_at = monotonic() + CLEANUP_INTERVAL
                except DatabaseError as error:
                    if lane == "broadcast":
                        self._pulse(stop, state="error", reason="database_error")
                    error_type = type(error).__name__
                    if warnings.permits(lane, error_type):
                        self._event(
                            "WARNING", "support.database_retry", "Telegram 私聊任务数据库暂不可用，将重试。",
                            lane=lane, error_type=error_type, retry_in_s=POLL_INTERVAL,
                        )
                stop.wait(POLL_INTERVAL)
        except Exception as error:
            errors.put(type(error).__name__)
            stop.set()
        finally:
            connections.close_all()

    def _tick(
        self, delivery: Callable[..., dict[str, int]], lane: str, stop: threading.Event,
        *, show_empty: bool, once: bool = False, cleanup: bool = False,
    ) -> None:
        started = monotonic()
        # 单次命令可能由已有事务的调用方执行，不能关闭正在使用的 MySQL 连接。
        if not connection.in_atomic_block:
            close_old_connections()

        # 只有群发循环能证明实际有人消费单发和群发。其它队列或一次性命令不能代报。
        revision = network_health.generation(WORKER) if lane == "broadcast" and not once else None
        last_progress = started
        delivery_started = False

        def stopping() -> bool:
            nonlocal last_progress
            if stop.is_set() or not network_enabled("telegram") or not module_enabled("telegram", *LANES[lane]):
                return True
            # 多个接收方顺序投递可能超过心跳有效期。仅在实际任务取得进展时续报。
            if revision is not None and monotonic() - last_progress >= 20:
                self._pulse(stop, generation=revision)
                last_progress = monotonic()
            return False

        delivery_started = not stopping()
        counts = delivery(stopping=stopping) if delivery_started else {}
        if revision is not None and not stop.is_set():
            if not network_enabled("telegram"):
                self._pulse(stop, state="waiting", reason="network_disabled", generation=revision)
            elif not module_enabled("telegram", *LANES[lane]):
                self._pulse(stop, state="waiting", reason="module_disabled", generation=revision)
            elif not delivery_started:
                self._pulse(stop, state="waiting", reason="starting", generation=revision)
            else:
                self._pulse(stop, generation=revision)
        # 关闭客服或机器人只暂停投递，回复映射及终态任务仍沿用原保留期限。
        if cleanup and not stop.is_set():
            counts["expired_links"] = cleanup_expired_reply_links()
            counts["expired_tasks"] = cleanup_expired_support_tasks()
        if not counts:
            return
        has_results = any(counts.values())
        if show_empty or has_results:
            self._event(
                "INFO" if once or has_results else "DEBUG",
                "support.batch_finished", "本批 Telegram 私聊任务已处理。",
                lane=lane, duration_ms=elapsed_ms(started), **counts,
            )
