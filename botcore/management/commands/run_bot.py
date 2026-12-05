import os
import threading
from dataclasses import dataclass, field

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections, connections

from botcore.models import TelegramBot
from botcore.services.telegram import TelegramBotAPITransport, handle_update


BOT_REFRESH_INTERVAL = 2


@dataclass(repr=False)
class BotPoller:
    bot: TelegramBot
    token: str
    stop_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread = field(init=False)


class Command(BaseCommand):
    help = "Run one or more Telegram bots (network access is disabled by default)."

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
        for update in transport.get_updates(offset=None, timeout=timeout):
            handle_update(update, transport, bot=bot)

    def _poll_forever(self, poller: BotPoller, timeout: int) -> None:
        stop_event = poller.stop_event
        offset = None
        try:
            transport = TelegramBotAPITransport(poller.token)
            self.stdout.write(f"机器人 #{poller.bot.id} 已开始轮询。")
            self.stdout.flush()
            while not stop_event.is_set():
                try:
                    updates = transport.get_updates(offset=offset, timeout=timeout)
                    if stop_event.is_set():
                        return
                    if updates:
                        close_old_connections()
                    for update in updates:
                        if stop_event.is_set():
                            return
                        handle_update(update, transport, bot=poller.bot)
                        offset = int(update["update_id"]) + 1
                except Exception as exc:
                    self.stderr.write(
                        f"机器人 #{poller.bot.id} 轮询失败（{type(exc).__name__}），将在 5 秒后重试。"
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

        timeout = max(1, int(os.getenv("TELEGRAM_POLL_TIMEOUT", "30")))

        if options["once"]:
            bots = self._load_bots(options["bot_ids"])
            self.stdout.write(f"开始单次轮询，共 {len(bots)} 个 Telegram 机器人。")
            try:
                for bot, token in bots:
                    self._poll_once(bot, token, timeout)
            except Exception:
                raise CommandError("Telegram 单次轮询失败。") from None
            return

        self.stdout.write("Telegram 轮询管理进程已启动。")
        self.stdout.flush()
        try:
            self._supervise(options["bot_ids"], timeout, threading.Event())
        except KeyboardInterrupt:
            self.stdout.write("Telegram 轮询管理进程已停止。")
