from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Event
from unittest.mock import call, patch

from django.db import close_old_connections, connections
from django.test import TransactionTestCase

from botcore.bot.polling import BotPoller
from botcore.bot.transport import TelegramBotIdentity
from botcore.bot.updates import TelegramReplyInProgress, handle_update
from botcore.management.commands.run_bot import Command
from botcore.models import TelegramBot, TelegramGroup, TelegramGroupMember, TelegramUpdateReceipt, TelegramUser


class TelegramPollingReplayTests(TransactionTestCase):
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
        bot = TelegramBot.objects.create(name="Polling bot")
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
        self.assertEqual(stdout.getvalue().count("INFO botcore.telegram bot.message_processed"), 2)
        self.assertEqual(stdout.getvalue().count(f"bot_id={bot.pk} command=/chatid replies_sent=1"), 1)
        self.assertIn("WARNING botcore.telegram bot.retry_scheduled", stderr.getvalue())
        self.assertIn("phase=process_update retry_in_s=5", stderr.getvalue())
        self.assertIn("error_type=TimeoutError", stderr.getvalue())
        for private_value in (token, private_detail, "private_bot_name"):
            self.assertNotIn(private_value, stdout.getvalue() + stderr.getvalue())
        self.assertEqual(TelegramUser.objects.get(telegram_id=42).message_count, 2)
        self.assertEqual(TelegramGroup.objects.get(telegram_id=-42).message_count, 2)
        self.assertEqual(TelegramGroupMember.objects.get(bot=bot).message_count, 2)
