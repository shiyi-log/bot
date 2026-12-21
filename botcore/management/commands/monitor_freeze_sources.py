"""独立读取可选的两种冻结预警来源。"""

import signal
import threading
from argparse import SUPPRESS
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import nullcontext
from http.client import HTTPException

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections, connections

from botcore import local_process_lock
from botcore.network_health import TTL, generation, pulse
from botcore.runtime_logging import RuntimeWarningLimiter, write_runtime_event
from botcore.tron.freeze_config import PENDING, SENTINEL_WARNING, availability
from botcore.tron.freeze_sentinel import SentinelUnavailable
from botcore.tron.freeze_sources import FreezeSource
from botcore.tron.redis_store import TronRedisUnavailable


def _failure_reason(error):
    if isinstance(error, TronRedisUnavailable):
        return "redis_unavailable"
    if isinstance(error, DatabaseError):
        return "database_error"
    if getattr(error, "retry_after", 0) > 15 or getattr(error, "code", None) == 429:
        return "rate_limited"
    return "upstream_error"


class Command(BaseCommand):
    help = "只读轮询待打包交易池和 TRONSentinel 冻结线索。"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="各来源读取一轮后退出。")
        parser.add_argument("--local-launcher", action="store_true", help=SUPPRESS)

    def handle(self, *args, once, local_launcher, **options):
        available = availability()
        sources = {PENDING: available["pending_available"], SENTINEL_WARNING: available["sentinel_available"]}
        if not any(sources.values()):
            if local_launcher:
                return
            raise CommandError(
                "请在运行设置核对待打包节点、HTTPS 主机名单和 TRON 网络开关，或启用 Telegram 个人账号网络。",
                returncode=78,
            )
        stop = threading.Event()
        self.output_lock = threading.Lock()
        # 常驻时保留两个独立循环。未配置的来源只复核开关，不连接第三方。
        lanes = [FreezeSource(kind) for kind, enabled in sources.items() if enabled or not once]
        if once:
            results = [self._loop(lane, stop, once=True) for lane in lanes]
            if not all(results):
                raise CommandError("部分冻结预警来源核验失败，请检查上方诊断。")
            return
        self.source_states = {}
        handlers = {}
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGINT, signal.SIGTERM):
                handlers[signum] = signal.signal(signum, lambda *_: stop.set())
        lock = nullcontext(True)
        if local_process_lock.fcntl is not None:
            lock = local_process_lock.local_database_process_lock(
                "freeze-sources", stop, lambda: self.stderr.write("同库已有冻结采集进程，等待接管。"),
            )
        try:
            with lock as acquired:
                if not acquired:
                    return
                self._run_sources(lanes, stop)
        finally:
            for signum, previous in handlers.items():
                signal.signal(signum, previous)

    def _run_sources(self, lanes, stop):
        try:
            with ThreadPoolExecutor(max_workers=len(lanes), thread_name_prefix="freeze-source") as pool:
                try:
                    workers = [pool.submit(self._loop, lane, stop) for lane in lanes]
                    done, _ = wait(workers, return_when=FIRST_COMPLETED)
                    for worker in done:
                        worker.result()
                finally:
                    stop.set()
        finally:
            pulse("monitor_freeze_sources", state="stopped")

    def _report(self, name, revisions, state, reason):
        overall, revision = revisions
        pulse(name, state=state, reason=reason, generation=revision)
        with self.output_lock:
            self.source_states[name] = state
            # 空闲来源不能冲掉另一个来源的故障；只有当前来源自己的结果才续期。
            priority = {"waiting": 0, "running": 1, "error": 2}
            if all(priority[state] >= priority[other] for other in self.source_states.values()):
                if state == "waiting":
                    reason = "no_sources"
                pulse("monitor_freeze_sources", state=state, reason=reason, generation=overall)

    def _retry_wait(self, stop, name, revisions, delay, reason):
        # 旧节点的限流不应让新节点等数小时。仅配置版本改变时提前结束等待，
        # 同一节点仍由客户端的限流截止时间约束。Telegram 的 FloodWait 完整保留。
        refresh = TTL.total_seconds() * 0.8
        interval = 2 if name == "freeze_pending" else refresh
        elapsed = 0
        while delay > interval:
            if stop.wait(interval):
                return
            delay -= interval
            elapsed += interval
            if name == "freeze_pending" and revisions[1]:
                try:
                    if generation(name) != revisions[1]:
                        return
                except DatabaseError:
                    return
            # 退避期间保留故障状态，不让等待中的正常进程被误判为失联。
            if elapsed >= refresh:
                self._report(name, revisions, "error", reason)
                elapsed = 0
        stop.wait(delay)

    def _loop(self, lane, stop, once=False):
        name = "freeze_pending" if lane.kind == PENDING else "freeze_sentinel"
        warnings = RuntimeWarningLimiter()
        try:
            while not stop.is_set():
                delay = 1 if lane.kind == PENDING else 15
                revisions = (None, None)
                try:
                    if not once:
                        close_old_connections()
                        revisions = generation("monitor_freeze_sources"), generation(name)
                    alerts, notices = lane.poll()
                except (SentinelUnavailable, HTTPException, OSError, ValueError, DatabaseError, TronRedisUnavailable) as exc:
                    delay = max(15, getattr(exc, "retry_after", 0))
                    if once or warnings.permits(lane.kind, type(exc).__name__):
                        with self.output_lock:
                            write_runtime_event(
                                self.stderr, "botcore.tron", "WARNING", "tron.freeze_source_failed",
                                "冻结预警来源读取失败。", source=lane.kind, error_type=type(exc).__name__,
                                retry_in_s=delay,
                            )
                    if once:
                        return False
                    reason = _failure_reason(exc)
                    self._report(name, revisions, "error", reason)
                    self._retry_wait(stop, name, revisions, delay, reason)
                else:
                    if once or alerts:
                        with self.output_lock:
                            write_runtime_event(
                                self.stdout, "botcore.tron", "INFO", "tron.freeze_source_checked",
                                "冻结线索检查完成。", source=lane.kind, alerts=alerts, notifications=notices,
                            )
                    if once:
                        return True
                    if lane.waiting_reason:
                        self._report(name, revisions, "waiting", lane.waiting_reason)
                        delay = 2
                    else:
                        self._report(name, revisions, "running", "")
                    stop.wait(delay)
        finally:
            if not once:
                pulse(name, state="stopped")
                connections.close_all()
