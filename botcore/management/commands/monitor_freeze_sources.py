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
from botcore.runtime_logging import RuntimeWarningLimiter, write_runtime_event
from botcore.tron.freeze_config import PENDING, SENTINEL_WARNING, availability
from botcore.tron.freeze_sentinel import SentinelUnavailable
from botcore.tron.freeze_sources import FreezeSource
from botcore.tron.redis_store import TronRedisUnavailable


class Command(BaseCommand):
    help = "只读轮询待打包交易池和 TRONSentinel 冻结线索。"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="各来源读取一轮后退出。")
        parser.add_argument("--local-launcher", action="store_true", help=SUPPRESS)

    def handle(self, *args, once, local_launcher, **options):
        available = availability()
        lanes = []
        if available["pending_available"]:
            lanes.append(FreezeSource(PENDING))
        if available["sentinel_available"]:
            lanes.append(FreezeSource(SENTINEL_WARNING))
        if not lanes:
            if local_launcher:
                return
            raise CommandError(
                "请核对待打包节点、HTTPS 主机名单和 TRON 网络开关，或启用 Telegram 个人账号网络。",
                returncode=78,
            )
        stop = threading.Event()
        self.output_lock = threading.Lock()
        if once:
            results = [self._loop(lane, stop, once=True) for lane in lanes]
            if not all(results):
                raise CommandError("部分冻结预警来源核验失败，请检查上方诊断。")
            return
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
                with ThreadPoolExecutor(max_workers=len(lanes), thread_name_prefix="freeze-source") as pool:
                    try:
                        workers = [pool.submit(self._loop, lane, stop) for lane in lanes]
                        done, _ = wait(workers, return_when=FIRST_COMPLETED)
                        for worker in done:
                            worker.result()
                    finally:
                        stop.set()
        finally:
            for signum, previous in handlers.items():
                signal.signal(signum, previous)

    def _loop(self, lane, stop, once=False):
        warnings = RuntimeWarningLimiter()
        try:
            while not stop.is_set():
                delay = 1 if lane.kind == PENDING else 15
                try:
                    if not once:
                        close_old_connections()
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
                else:
                    if once or alerts:
                        with self.output_lock:
                            write_runtime_event(
                                self.stdout, "botcore.tron", "INFO", "tron.freeze_source_checked",
                                "冻结线索检查完成。", source=lane.kind, alerts=alerts, notifications=notices,
                            )
                    if once:
                        return True
                stop.wait(delay)
        finally:
            if not once:
                connections.close_all()
