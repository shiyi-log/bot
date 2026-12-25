from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Event
from unittest.mock import call, patch
from urllib.error import URLError

from django.db import close_old_connections, connections
from django.test import TransactionTestCase

from botcore.bot.polling import BotPoller
from botcore.bot.transport import TelegramBotIdentity
from botcore.bot.updates import TelegramReplyInProgress, handle_update
from botcore.management.commands.run_bot import Command
from botcore.models import TelegramBot, TelegramGroup, TelegramGroupMember, TelegramUpdateReceipt, TelegramUser


@patch.dict("os.environ", ENABLE_TELEGRAM_NETWORK="1")
class TelegramPollingReplayTests(TransactionTestCase):
    @patch("botcore.bot.polling.TelegramBotAPITransport")
    def test_invalid_welcome_sends_literal_and_advances_past_next_command(self, transport_class):
        template = "欢迎 {first_name} {last_name[0]}"
        bot = TelegramBot.objects.create(name="欢迎测试", enabled=True, welcome_message=template)
        poller = BotPoller(bot, "17:synthetic-polling")
        transport = transport_class.return_value
        transport.get_me.return_value = TelegramBotIdentity(17, "欢迎测试", "example_bot")

        def get_updates(offset, timeout):
            if transport.get_updates.call_count > 1:
                poller.stop_event.set()
                return []
            message = {"from": {"id": 42, "first_name": "小明"}, "chat": {"id": 42, "type": "private"}}
            return [
                {"update_id": 21, "message": {**message, "text": "/start"}},
                {"update_id": 22, "message": {**message, "text": "/id"}},
            ]

        transport.get_updates.side_effect = get_updates
        with patch.object(poller.stop_event, "wait") as retry:
            Command(stdout=StringIO(), stderr=StringIO()).polling._poll_forever(poller, timeout=1)

        retry.assert_not_called()
        transport.get_updates.assert_called_with(offset=23, timeout=1)
        self.assertEqual([item.kwargs["text"] for item in transport.send_message.call_args_list], [
            template, "用户 ID: 42",
        ])
        self.assertEqual(bot.update_receipts.filter(pending_replies=[]).count(), 2)

    def test_concurrent_replay_cannot_send_while_another_worker_owns_the_reply(self):
        bot = TelegramBot.objects.create(name="Polling bot")
        update = {"update_id": 73, "message": {
            "from": {"id": 42}, "chat": {"id": -42, "type": "group"}, "text": "/chatid",
        }}
        send_started = Event()
        release_send = Event()

        def send(chat_id, text, reply_markup):
            send_started.set()
            if not release_send.wait(3):
                raise TimeoutError

        class Transport:
            send_message = staticmethod(send)

        def first_worker():
            close_old_connections()
            try:
                return handle_update(update, Transport(), bot=bot)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            first = executor.submit(first_worker)
            try:
                self.assertTrue(send_started.wait(3))
                with self.assertRaises(TelegramReplyInProgress):
                    handle_update(update, Transport(), bot=bot)
            finally:
                release_send.set()
            self.assertEqual(first.result(timeout=3).replies_sent, 1)

        self.assertEqual(handle_update(update, Transport(), bot=bot).replies_sent, 0)
        self.assertEqual(TelegramUpdateReceipt.objects.count(), 1)
        self.assertEqual(TelegramUser.objects.get(telegram_id=42).message_count, 1)
        self.assertEqual(TelegramGroupMember.objects.get(bot=bot).message_count, 1)

    @patch("botcore.bot.polling.TelegramBotAPITransport")
    def test_reply_retry_replays_update_before_acknowledging_and_clears_acknowledged_offset(self, transport_class):
        bot = TelegramBot.objects.create(name="Polling bot", enabled=True)
        token = "17:fake-polling-replay-token"
        private_detail = "private reply failure detail"
        poller = BotPoller(bot, token)
        transport = transport_class.return_value
        transport.get_me.return_value = TelegramBotIdentity(17, "Polling bot", None)
        transport.send_message.side_effect = [None, TimeoutError(f"{private_detail}: {token}"), None]
        first = {"update_id": 72, "message": {
            "from": {"id": 42}, "chat": {"id": -42, "type": "group"}, "text": "/id",
        }}
        second = {"update_id": 73, "message": {
            "from": {"id": 42}, "chat": {"id": -42, "type": "group"}, "text": "/chatid@private_bot_name",
        }}

        def get_updates(offset, timeout):
            match transport.get_updates.call_count:
                case 1:
                    return [first, second]
                case 2:
                    return [second]
                case 3:
                    return []
                case _:
                    poller.stop_event.set()
                    return []

        transport.get_updates.side_effect = get_updates
        stdout, stderr = StringIO(), StringIO()
        command = Command(stdout=stdout, stderr=stderr)
        with patch.object(poller.stop_event, "wait") as retry:
            command.polling._poll_forever(poller, timeout=1)

        retry.assert_called_once_with(5)
        self.assertEqual(transport.get_updates.call_args_list, [
            call(offset=None, timeout=0),
            call(offset=73, timeout=1),
            call(offset=74, timeout=1),
            call(offset=None, timeout=1),
        ])
        self.assertEqual(transport.send_message.call_count, 3)
        self.assertEqual(stdout.getvalue().count("信息 [Telegram] 群组｜发送者"), 2)
        self.assertEqual(stdout.getvalue().count("命令=/chatid 回复数=1"), 1)
        self.assertIn("警告 [Telegram] 机器人操作失败，将重试。", stderr.getvalue())
        self.assertIn("阶段=处理更新 重试等待=5 秒", stderr.getvalue())
        self.assertIn("错误类型=超时", stderr.getvalue())
        for private_value in (token, private_detail, "private_bot_name"):
            self.assertNotIn(private_value, stdout.getvalue() + stderr.getvalue())
        self.assertEqual(TelegramUser.objects.get(telegram_id=42).message_count, 2)
        self.assertEqual(TelegramGroup.objects.get(telegram_id=-42).message_count, 2)
        self.assertEqual(TelegramGroupMember.objects.get(bot=bot).message_count, 2)

    @patch("botcore.bot.polling.TelegramBotAPITransport")
    def test_get_updates_network_error_logs_chinese_and_resumes_polling(self, transport_class):
        bot = TelegramBot.objects.create(name="Polling bot", enabled=True)
        token = "17:fake-polling-network-token"
        private_detail = f"https://example.test/bot{token}/getUpdates"
        poller = BotPoller(bot, token)
        transport = transport_class.return_value
        transport.get_me.return_value = TelegramBotIdentity(17, "Polling bot", None)

        def get_updates(offset, timeout):
            if transport.get_updates.call_count == 2:
                raise URLError(private_detail)
            if transport.get_updates.call_count == 3:
                poller.stop_event.set()
            return []

        transport.get_updates.side_effect = get_updates
        stdout, stderr = StringIO(), StringIO()
        with patch.object(poller.stop_event, "wait") as retry:
            Command(stdout=stdout, stderr=stderr).polling._poll_forever(poller, timeout=30)

        retry.assert_called_once_with(5)
        self.assertEqual(transport.get_updates.call_args_list, [
            call(offset=None, timeout=0),
            call(offset=None, timeout=30),
            call(offset=None, timeout=30),
        ])
        warning, = stderr.getvalue().splitlines()
        self.assertRegex(
            warning, rf"警告 \[Telegram\] 机器人操作失败，将重试。 机器人编号={bot.pk} "
            r"阶段=轮询 重试等待=5 秒 耗时=\d+ 毫秒 错误类型=网络请求失败$",
        )
        self.assertNotIn(token, warning)
        self.assertNotIn(private_detail, warning)
