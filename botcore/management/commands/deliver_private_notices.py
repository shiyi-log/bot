"""处理已获授权的第三方私聊通知队列。"""

import signal
import threading
from argparse import SUPPRESS
from time import monotonic

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections, connection

from botcore.modules import module_enabled
from botcore.private_notices.delivery import deliver_due, prune_deliveries
from botcore.private_notices.providers import network_enabled
from botcore.runtime_logging import RuntimeWarningLimiter, write_runtime_event


class Command(BaseCommand):
    help = "投递第三方私聊通知，默认关闭网络。可离线清理过期记录。"

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--once", action="store_true", help="投递一批并退出。")
        mode.add_argument("--prune-only", action="store_true", help="仅清理过期通知，不发送任何消息。")
        parser.add_argument("--local-launcher", action="store_true", help=SUPPRESS)

    def _event(self, level, event, message, **fields):
        stream = self.stderr if level in {"WARNING", "ERROR"} else self.stdout
        write_runtime_event(stream, "botcore.telegram", level, f"private_notice.{event}", message, **fields)

    def handle(self, *args, once, prune_only, local_launcher, **options):
        if not prune_only and not network_enabled():
            if local_launcher:
                return
            raise CommandError("第三方私聊通知未启用。请设置 ENABLE_PRIVATE_NOTICE_NETWORK=1。")
        stop = threading.Event()
        handlers = {}
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGINT, signal.SIGTERM):
                handlers[signum] = signal.signal(signum, lambda *_: stop.set())
        try:
            if prune_only:
                self._event("INFO", "pruned", "已清理过期私聊通知。", **prune_deliveries())
                return
            self._event("INFO", "started", "第三方私聊通知投递已启动。")
            self._run(stop, once)
            self._event("INFO", "stopped", "第三方私聊通知投递已停止。")
        except Exception as error:
            raise CommandError(f"私聊通知任务异常退出（{type(error).__name__}）。") from None
        finally:
            for signum, handler in handlers.items():
                signal.signal(signum, handler)

    def _run(self, stop, once):
        warnings = RuntimeWarningLimiter()
        cleanup_at = 0.0
        while not stop.is_set():
            try:
                if not connection.in_atomic_block:
                    close_old_connections()
                if not module_enabled("private_notices"):
                    if once:
                        return
                    stop.wait(2)
                    continue
                if monotonic() >= cleanup_at:
                    cleaned = prune_deliveries()
                    if any(cleaned.values()):
                        self._event("INFO", "pruned", "已清理过期私聊通知。", **cleaned)
                    cleanup_at = monotonic() + 60
                counts = deliver_due(stopping=stop.is_set)
                if once or any(counts.values()):
                    level = "ERROR" if counts["failed"] else "INFO"
                    self._event(level, "batch_finished", "本批第三方私聊通知已处理。", **counts)
            except DatabaseError as error:
                if once:
                    raise
                if warnings.permits(type(error).__name__):
                    self._event(
                        "WARNING", "database_retry", "私聊通知数据库暂不可用，将重试。",
                        error_type=type(error).__name__, retry_in_s=2,
                    )
            if once:
                return
            stop.wait(2)
