import os
import signal
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.error import HTTPError

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections, connections
from django.utils import timezone

from botcore.models import TelegramBot
from botcore.services.telegram import TelegramBotAPITransport, TelegramTransport, handle_update


BOT_REFRESH_INTERVAL = 2


def error_summary(error: Exception) -> str:
    # 异常正文可能包含带令牌的 Telegram 请求地址。
    if isinstance(error, HTTPError):
        return f"HTTP {error.code}"
    return type(error).__name__


@dataclass(repr=False)
class BotPoller:
    bot: TelegramBot
    token: str
    stop_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread = field(init=False)


class Command(BaseCommand):
    help = "Run one or more Telegram bots (network access is disabled by default)."
    debug_logs = False

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Fetch one update batch per bot and exit.")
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
            raise CommandError(f"找不到以下已启用的机器人：{', '.join(map(str, missing))}。")
        if not bots:
            raise CommandError("当前没有已启用的 Telegram 机器人。")

        configured: list[tuple[TelegramBot, str]] = []
        for bot in bots:
            token = bot.resolve_token()
            if token:
                configured.append((bot, token))
            else:
                self.stderr.write(
                    self.style.WARNING(
                        f"机器人 #{bot.id} 没有可用令牌，已跳过。"
                    )
                )
        if not configured:
            raise CommandError("已启用的 Telegram 机器人均没有可用令牌。")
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
        result = handle_update(update, transport, bot=bot)
        if result.user_id is not None:
            event = result.command or "Telegram 消息"
            timestamp = timezone.localtime()
            self.stdout.write(
                f"[机器人] {timestamp:%Y-%m-%d %H:%M:%S} 机器人 #{bot.id} "
                f"已处理 {event}，发送 {result.replies_sent} 条回复。"
            )
            self.stdout.flush()
        return result.replies_sent

    def _debug(self, message: str) -> None:
        self.stdout.write(f"[机器人调试] {message}")
        self.stdout.flush()

    def _get_updates(
        self, transport: TelegramBotAPITransport, bot_id: int, offset: int | None, timeout: int,
    ) -> list[dict[str, Any]]:
        if not self.debug_logs:
            return transport.get_updates(offset=offset, timeout=timeout)
        self._debug(f"机器人 #{bot_id} 开始请求 Telegram 更新，长轮询超时 {timeout} 秒。")
        started = time.monotonic()
        updates = transport.get_updates(offset=offset, timeout=timeout)
        self._debug(
            f"机器人 #{bot_id} 收到 {len(updates)} 条更新，请求耗时 {time.monotonic() - started:.2f} 秒。"
        )
        return updates

    def _log_batch_result(self, bot_id: int, count: int, replies: int, started: float) -> None:
        if self.debug_logs and count:
            self._debug(
                f"机器人 #{bot_id} 已处理 {count} 条更新，发送 {replies} 条回复，"
                f"处理耗时 {time.monotonic() - started:.2f} 秒。"
            )

    def _poll_forever(self, poller: BotPoller, timeout: int) -> None:
        stop_event = poller.stop_event
        offset = None
        identity = None
        ready = False
        try:
            transport = TelegramBotAPITransport(poller.token)
            while not stop_event.is_set():
                try:
                    if identity is None:
                        identity = transport.get_me()
                        if stop_event.is_set():
                            return
                    # An immediate first request confirms polling before the normal long polls.
                    updates = self._get_updates(transport, poller.bot.id, offset, timeout if ready else 0)
                    # The successful request already acknowledged the previous offset.
                    offset = None
                    if stop_event.is_set():
                        return
                    if not ready:
                        username = repr(f"@{identity.username}") if identity.username else "未设置"
                        self.stdout.write(
                            f"[机器人] 机器人 #{poller.bot.id} 启动成功，"
                            f"名称 {identity.name!r}，用户名 {username}，Telegram ID {identity.telegram_id}。"
                        )
                        self.stdout.flush()
                        ready = True
                    if updates:
                        close_old_connections()
                    started = time.monotonic()
                    replies = 0
                    for update in updates:
                        if stop_event.is_set():
                            return
                        replies += self._process_update(update, transport, poller.bot)
                        offset = int(update["update_id"]) + 1
                    self._log_batch_result(poller.bot.id, len(updates), replies, started)
                except Exception as exc:
                    action = "轮询" if ready else "启动检查"
                    self.stderr.write(
                        f"机器人 #{poller.bot.id} {action}失败（{error_summary(exc)}），将在 5 秒后重试。"
                    )
                    stop_event.wait(5)
        finally:
            connections.close_all()
            self.stdout.write(f"机器人 #{poller.bot.id} 的轮询已停止。")
            self.stdout.flush()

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
            self.stderr.write(f"刷新 Telegram 机器人配置失败（{type(exc).__name__}）。")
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
                    self.stdout.write(
                        f"正在停止机器人 #{bot_id} 的轮询。机器人已停用、已删除或没有可用令牌。"
                    )
                else:
                    self.stdout.write(
                        f"机器人 #{bot_id} 的令牌已变更，轮询将在旧线程退出后重启。"
                    )
                self.stdout.flush()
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
        self, bot_ids: list[int] | None, timeout: int, stop_event: threading.Event,
    ) -> None:
        pollers: dict[int, BotPoller] = {}
        was_idle = False
        try:
            while not stop_event.is_set():
                idle = self._reconcile_pollers(pollers, bot_ids, timeout)
                if idle and not was_idle:
                    self.stdout.write("当前没有可轮询的机器人，正在等待启用并配置可用令牌。")
                    self.stdout.flush()
                if idle is not None:
                    was_idle = idle
                stop_event.wait(BOT_REFRESH_INTERVAL)
        finally:
            for poller in pollers.values():
                poller.stop_event.set()
            for poller in pollers.values():
                poller.thread.join(timeout=timeout + 2)

    def handle(self, *args, **options):
        if os.getenv("ENABLE_TELEGRAM_NETWORK", "0") != "1":
            raise CommandError("Telegram 网络访问未启用。请显式设置 ENABLE_TELEGRAM_NETWORK=1。")

        self.debug_logs = options["verbosity"] >= 2
        try:
            timeout = max(1, int(os.getenv("TELEGRAM_POLL_TIMEOUT", "30")))
        except ValueError:
            raise CommandError("TELEGRAM_POLL_TIMEOUT 必须为整数。") from None

        if options["once"]:
            bots = self._load_bots(options["bot_ids"])
            self.stdout.write(f"开始单次轮询，共 {len(bots)} 个 Telegram 机器人。")
            for bot, token in bots:
                try:
                    self._poll_once(bot, token, timeout)
                except Exception as exc:
                    self.stderr.write(f"机器人 #{bot.id} 单次轮询失败（{error_summary(exc)}）。")
                    raise CommandError("Telegram 单次轮询失败。") from None
            return

        self.stdout.write("Telegram 轮询管理进程已启动。")
        self.stdout.flush()
        if self.debug_logs:
            scope = ", ".join(map(str, options["bot_ids"] or ())) or "全部机器人"
            self._debug(f"轮询范围：{scope}。配置刷新间隔 {BOT_REFRESH_INTERVAL} 秒，长轮询超时 {timeout} 秒。")
        stop_event = threading.Event()
        previous_sigterm = None
        if threading.current_thread() is threading.main_thread():
            previous_sigterm = signal.signal(signal.SIGTERM, lambda *_: stop_event.set())
        try:
            self._supervise(options["bot_ids"], timeout, stop_event)
        except KeyboardInterrupt:
            pass
        finally:
            if previous_sigterm is not None:
                signal.signal(signal.SIGTERM, previous_sigterm)
            self.stdout.write("Telegram 轮询管理进程已停止。")
            self.stdout.flush()
