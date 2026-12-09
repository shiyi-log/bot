import os
import signal
import threading
import time
from argparse import SUPPRESS
from contextlib import nullcontext
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections, connections

from botcore.management.dev_polling import polling_process_lock
from botcore.models import TelegramBot
from botcore.runtime_logging import (
    RuntimeLogValue,
    RuntimeWarningLimiter,
    elapsed_ms,
    format_runtime_event,
    runtime_error_fields,
    write_runtime_event,
)
from botcore.services.telegram import TelegramBotAPITransport, TelegramTransport, handle_update
from botcore.services.telegram_middleware import compose_update_handler, log_processed_message


BOT_REFRESH_INTERVAL = 2
BOT_RETRY_INTERVAL = 5
LOG_COMPONENT = "botcore.telegram"


@dataclass(repr=False)
class BotPoller:
    bot: TelegramBot
    token: str
    stop_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread = field(init=False)


class Command(BaseCommand):
    help = "Run one or more Telegram bots (network access is disabled by default)."
    debug_logs = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.warnings = RuntimeWarningLimiter()
        self._handle_update = compose_update_handler(
            handle_update,
            [partial(log_processed_message, emit=self._event)],
        )

    def _event(self, level: str, event: str, message: str, **fields: RuntimeLogValue) -> None:
        if level == "DEBUG" and not self.debug_logs:
            return
        output = self.stderr if level in {"WARNING", "ERROR"} else self.stdout
        write_runtime_event(output, LOG_COMPONENT, level, event, message, **fields)

    def _command_error(self, event: str, message: str, **fields: RuntimeLogValue) -> CommandError:
        return CommandError(format_runtime_event(LOG_COMPONENT, "ERROR", event, message, **fields))

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Fetch one update batch per bot and exit.")
        parser.add_argument("--local-launcher", action="store_true", help=SUPPRESS)
        parser.add_argument(
            "--bot-id",
            action="append",
            type=int,
            dest="bot_ids",
            help="Manage only this bot. Repeat to select multiple bots.",
        )

    def _enabled_bots(self, bot_ids: list[int] | None) -> list[TelegramBot]:
        queryset = TelegramBot.objects.filter(enabled=True)
        if bot_ids:
            queryset = queryset.filter(id__in=bot_ids)
        return list(queryset.order_by("id"))

    def _load_bots(self, bot_ids: list[int] | None) -> list[tuple[TelegramBot, str]]:
        bots = self._enabled_bots(bot_ids)
        if bot_ids and len(bots) != len(set(bot_ids)):
            found = {bot.id for bot in bots}
            missing = sorted(set(bot_ids) - found)
            raise self._command_error(
                "bot.selection_unavailable", "找不到指定的已启用机器人。", bot_ids=",".join(map(str, missing)),
            )
        if not bots:
            raise self._command_error("bot.selection_empty", "当前没有已启用的 Telegram 机器人。")

        configured: list[tuple[TelegramBot, str]] = []
        for bot in bots:
            token = bot.resolve_token()
            if token:
                configured.append((bot, token))
            else:
                self._event("WARNING", "bot.credential_unavailable", "没有可用令牌，已跳过。", bot_id=bot.id)
        if not configured:
            raise self._command_error("bot.credentials_empty", "已启用的 Telegram 机器人均没有可用令牌。")
        return configured

    def _poll_once(self, bot: TelegramBot, token: str, timeout: int) -> None:
        transport = TelegramBotAPITransport(token)
        updates = self._get_updates(transport, bot.id, offset=None, timeout=timeout)
        started = time.monotonic()
        replies = 0
        for update in updates:
            replies += self._process_update(update, transport, bot)
        self._log_batch_result(bot.id, len(updates), replies, started)

    def _process_update(
        self, update: dict[str, Any], transport: TelegramTransport, bot: TelegramBot,
    ) -> int:
        return self._handle_update(update, transport, bot=bot).replies_sent

    def _get_updates(
        self, transport: TelegramBotAPITransport, bot_id: int, offset: int | None, timeout: int,
    ) -> list[dict[str, Any]]:
        if not self.debug_logs:
            return transport.get_updates(offset=offset, timeout=timeout)
        self._event("DEBUG", "bot.poll_started", "开始请求 Telegram 更新。", bot_id=bot_id, timeout_s=timeout)
        started = time.monotonic()
        updates = transport.get_updates(offset=offset, timeout=timeout)
        self._event(
            "DEBUG", "bot.poll_finished", "更新请求完成。" if updates else "空轮询完成。",
            bot_id=bot_id, updates=len(updates), duration_ms=elapsed_ms(started),
        )
        return updates

    def _log_batch_result(self, bot_id: int, count: int, replies: int, started: float) -> None:
        if self.debug_logs and count:
            self._event(
                "DEBUG", "bot.batch_processed", "已处理本批更新。", bot_id=bot_id, updates=count,
                replies_sent=replies, duration_ms=elapsed_ms(started),
            )

    def _poll_forever(self, poller: BotPoller, timeout: int) -> None:
        stop_event = poller.stop_event
        offset = None
        identity = None
        ready = False
        try:
            transport = TelegramBotAPITransport(poller.token)
            while not stop_event.is_set():
                phase = "identity" if identity is None else "poll"
                started = time.monotonic()
                try:
                    if identity is None:
                        identity = transport.get_me()
                        if stop_event.is_set():
                            return
                    # An immediate first request confirms polling before the normal long polls.
                    phase = "poll"
                    started = time.monotonic()
                    updates = self._get_updates(transport, poller.bot.id, offset, timeout if ready else 0)
                    # The successful request already acknowledged the previous offset.
                    offset = None
                    if stop_event.is_set():
                        return
                    if not ready:
                        self._event(
                            "INFO", "bot.started", "机器人启动成功，已进入轮询。", bot_id=poller.bot.id,
                            telegram_bot_id=identity.telegram_id,
                            username=f"@{identity.username}" if identity.username else None,
                            name=identity.name,
                        )
                        ready = True
                    phase = "process_update"
                    started = time.monotonic()
                    if updates:
                        close_old_connections()
                    replies = 0
                    for update in updates:
                        if stop_event.is_set():
                            return
                        replies += self._process_update(update, transport, poller.bot)
                        offset = int(update["update_id"]) + 1
                    self._log_batch_result(poller.bot.id, len(updates), replies, started)
                except Exception as exc:
                    fields = runtime_error_fields(exc)
                    if self.warnings.permits("poll", poller.bot.id, phase, *fields.values()):
                        self._event(
                            "WARNING", "bot.retry_scheduled", "机器人操作失败，将重试。", bot_id=poller.bot.id,
                            phase=phase, retry_in_s=BOT_RETRY_INTERVAL, duration_ms=elapsed_ms(started), **fields,
                        )
                    stop_event.wait(BOT_RETRY_INTERVAL)
        finally:
            connections.close_all()
            self._event("INFO", "bot.stopped", "机器人轮询已停止。", bot_id=poller.bot.id)

    def _reconcile_pollers(
        self, pollers: dict[int, BotPoller], bot_ids: list[int] | None, timeout: int,
    ) -> bool | None:
        close_old_connections()
        try:
            desired: dict[int, tuple[TelegramBot, str]] = {}
            for bot in self._enabled_bots(bot_ids):
                token = bot.resolve_token()
                if token:
                    desired[bot.id] = (bot, token)
        except DatabaseError as exc:
            if self.warnings.permits("refresh", type(exc).__name__):
                self._event(
                    "WARNING", "bot.config_refresh_failed", "刷新 Telegram 机器人配置失败，将重试。",
                    retry_in_s=BOT_REFRESH_INTERVAL, **runtime_error_fields(exc),
                )
            return None

        for bot_id, poller in list(pollers.items()):
            if not poller.thread.is_alive():
                del pollers[bot_id]
                continue
            # A stopping thread remains registered until it has finished its request.
            bot, token = desired.get(bot_id, (None, ""))
            if bot is None or poller.token != token:
                if poller.stop_event.is_set():
                    continue
                if bot is None:
                    self._event(
                        "INFO", "bot.stop_requested", "机器人已停用、已删除或没有可用令牌，正在停止轮询。",
                        bot_id=bot_id,
                    )
                else:
                    self._event(
                        "INFO", "bot.restart_requested", "令牌已变更，轮询将在旧线程退出后重启。", bot_id=bot_id,
                    )
                poller.stop_event.set()
            else:
                poller.bot = bot

        for bot_id, (bot, token) in desired.items():
            if bot_id in pollers:
                continue
            poller = BotPoller(bot, token)
            poller.thread = threading.Thread(
                target=self._poll_forever, args=(poller, timeout),
                name=f"telegram-bot-{bot_id}", daemon=True,
            )
            poller.thread.start()
            pollers[bot_id] = poller
        return not pollers

    def _supervise(
        self, bot_ids: list[int] | None, timeout: int, stop_event: threading.Event, *, local_launcher: bool = False,
    ) -> None:
        pollers: dict[int, BotPoller] = {}
        was_idle = False
        try:
            while not stop_event.is_set():
                idle = self._reconcile_pollers(pollers, bot_ids, timeout)
                if idle and not was_idle:
                    self._event("WARNING", "bot.config_waiting", "当前没有可轮询的机器人，正在等待配置。")
                if idle is not None:
                    was_idle = idle
                stop_event.wait(BOT_REFRESH_INTERVAL)
        finally:
            for poller in pollers.values():
                poller.stop_event.set()
            # Local takeover must wait until the previous launcher has finished polling.
            join_timeout = None if local_launcher else timeout + 2
            for poller in pollers.values():
                poller.thread.join(timeout=join_timeout)

    def handle(self, *args, **options):
        if os.getenv("ENABLE_TELEGRAM_NETWORK", "0") != "1":
            raise self._command_error(
                "bot.network_disabled", "Telegram 网络访问未启用。请显式设置 ENABLE_TELEGRAM_NETWORK=1。",
            )

        local_launcher = options["local_launcher"]
        if local_launcher and (options["once"] or options["bot_ids"]):
            raise self._command_error(
                "bot.invalid_local_launcher_options", "本地启动器只支持常驻轮询，不能使用 --once 或 --bot-id。",
            )

        self.debug_logs = options["verbosity"] >= 2
        try:
            timeout = max(1, int(os.getenv("TELEGRAM_POLL_TIMEOUT", "30")))
        except ValueError:
            raise self._command_error("bot.invalid_poll_timeout", "TELEGRAM_POLL_TIMEOUT 必须为整数。") from None

        if options["once"]:
            bots = self._load_bots(options["bot_ids"])
            self._event("INFO", "bot.once_started", "开始单次轮询。", bots=len(bots))
            for bot, token in bots:
                try:
                    self._poll_once(bot, token, timeout)
                except Exception as exc:
                    raise self._command_error(
                        "bot.once_failed", "Telegram 单次轮询失败。", bot_id=bot.id, **runtime_error_fields(exc),
                    ) from None
            self._event("INFO", "bot.once_finished", "单次轮询已完成。", bots=len(bots))
            return

        self._event("INFO", "bot.supervisor_started", "Telegram 轮询管理进程已启动。")
        if self.debug_logs:
            scope = ",".join(map(str, options["bot_ids"] or ())) or "all"
            self._event(
                "DEBUG", "bot.supervisor_configured", "Telegram 轮询管理配置。", bot_ids=scope,
                refresh_interval_s=BOT_REFRESH_INTERVAL, timeout_s=timeout,
            )
        stop_event = threading.Event()
        previous_handlers = {}
        if threading.current_thread() is threading.main_thread():
            signals = (signal.SIGTERM, signal.SIGINT) if local_launcher else (signal.SIGTERM,)
            for signum in signals:
                previous_handlers[signum] = signal.signal(signum, lambda *_: stop_event.set())
        try:
            def report_lock_wait():
                self._event("WARNING", "bot.supervisor_lock_waiting", "同一个 SQLite 库已有本地轮询进程，正在等待接管。")

            lock = polling_process_lock(stop_event, report_lock_wait) if local_launcher else nullcontext(True)
            with lock as acquired:
                if acquired:
                    self._supervise(options["bot_ids"], timeout, stop_event, local_launcher=local_launcher)
        except KeyboardInterrupt:
            pass
        finally:
            for signum, handler in previous_handlers.items():
                signal.signal(signum, handler)
            self._event("INFO", "bot.supervisor_stopped", "Telegram 轮询管理进程已停止。")
