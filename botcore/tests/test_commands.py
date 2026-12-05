import threading
import traceback
from io import StringIO
from unittest.mock import call, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from botcore.crypto import encrypt_text
from botcore.management.commands.run_bot import Command
from botcore.models import TelegramBot


class FailClosedCommandTests(TestCase):
    @patch("botcore.management.commands.run_bot.TelegramBotAPITransport")
    @patch.dict("os.environ", {"ENABLE_TELEGRAM_NETWORK": "0"}, clear=False)
    def test_run_bot_rejects_network_by_default(self, transport_class):
        TelegramBot.objects.create(
            name="Configured",
            token_ciphertext=encrypt_text("1:fake-stored-token-for-tests"),
            enabled=True,
        )

        for arguments in ((), ("--once",)):
            with self.assertRaisesMessage(CommandError, "Telegram network is disabled"):
                call_command("run_bot", *arguments, stdout=StringIO())

        transport_class.assert_not_called()

    @patch.dict("os.environ", {"ENABLE_TRON_NETWORK": "0"}, clear=False)
    def test_monitor_tron_rejects_network_by_default(self):
        with self.assertRaisesMessage(CommandError, "TRON network is disabled"):
            call_command("monitor_tron", "--once", stdout=StringIO())

    @patch.dict("os.environ", {"ENABLE_TRON_NETWORK": "0"}, clear=False)
    def test_scan_tron_blocks_rejects_network_by_default(self):
        with self.assertRaisesMessage(CommandError, "TRON network is disabled"):
            call_command("scan_tron_blocks", "--once", stdout=StringIO())

    @patch("botcore.management.commands.run_bot.TelegramBotAPITransport")
    @patch.dict("os.environ", {
        "ENABLE_TELEGRAM_NETWORK": "1",
        "MAIN_BOT_TOKEN": "test-main-token",
        "SUPPORT_BOT_TOKEN": "test-support-token",
        "UNREADABLE_BOT_TOKEN": "test-unused-fallback-token",
    }, clear=False)
    def test_run_bot_once_polls_each_enabled_configured_bot(self, transport_class):
        TelegramBot.objects.create(name="Main", token_env_var="MAIN_BOT_TOKEN", enabled=True)
        stored_token = "1:fake-stored-support-token-for-tests"
        TelegramBot.objects.create(
            name="Support",
            token_env_var="SUPPORT_BOT_TOKEN",
            token_ciphertext=encrypt_text(stored_token),
            enabled=True,
        )
        TelegramBot.objects.create(
            name="Unreadable",
            token_env_var="UNREADABLE_BOT_TOKEN",
            token_ciphertext="fernet:unreadable",
            enabled=True,
        )
        transport_class.return_value.get_updates.return_value = []

        call_command("run_bot", "--once", stdout=StringIO())

        self.assertEqual(transport_class.call_args_list, [call("test-main-token"), call(stored_token)])
        self.assertEqual(transport_class.return_value.get_updates.call_count, 2)

    @patch("botcore.management.commands.run_bot.TelegramBotAPITransport")
    @patch.dict("os.environ", {"ENABLE_TELEGRAM_NETWORK": "1"}, clear=False)
    def test_run_bot_once_hides_token_in_transport_errors(self, transport_class):
        stored_token = "1:fake-error-token-for-local-tests"
        TelegramBot.objects.create(
            name="Configured", token_ciphertext=encrypt_text(stored_token), enabled=True,
        )
        transport_class.return_value.get_updates.side_effect = RuntimeError(f"Failed URL: /bot{stored_token}/")

        with self.assertRaisesMessage(CommandError, "Telegram polling failed.") as raised:
            call_command("run_bot", "--once", stdout=StringIO())

        self.assertNotIn(stored_token, "".join(traceback.format_exception(raised.exception)))


class PendingPoll:
    def __init__(self, updates=()):
        self.started = threading.Event()
        self.release = threading.Event()
        self.thread = None
        self.updates = updates

    def get_updates(self, offset, timeout):
        self.thread = threading.current_thread()
        self.started.set()
        self.release.wait(5)
        return self.updates


class TelegramBotSupervisorTests(TransactionTestCase):
    @patch("botcore.management.commands.run_bot.handle_update")
    @patch("botcore.management.commands.run_bot.TelegramBotAPITransport")
    def test_running_supervisor_applies_start_stop_restart_and_token_rotation(
        self, transport_class, handle_update,
    ):
        initial_token = "1:fake-initial-test-token"
        replacement_token = "1:fake-replacement-test-token"
        bot = TelegramBot.objects.create(
            name="Controlled",
            token_ciphertext=encrypt_text(initial_token),
        )
        TelegramBot.objects.create(
            name="Outside worker scope",
            token_ciphertext=encrypt_text("2:fake-other-test-token"),
            enabled=True,
        )
        client = APIClient()
        detail_url = f"/api/bots/{bot.pk}/"
        stdout, stderr = StringIO(), StringIO()
        command = Command(stdout=stdout, stderr=stderr)
        stop = threading.Event()
        first = PendingPoll([{"update_id": 1}])
        restarted = PendingPoll([{"update_id": 2}])
        rotated = PendingPoll()
        polls = (first, restarted, rotated)
        transport_class.side_effect = polls

        def patch_bot(**payload):
            response = client.patch(detail_url, payload, format="json")
            self.assertEqual(response.status_code, 200)
            return response.data

        def finish_poll(poll):
            poll.release.set()
            poll.thread.join(3)
            self.assertFalse(poll.thread.is_alive())
            handle_update.assert_not_called()

        def exercise_controls():
            transport_class.assert_not_called()
            yield

            self.assertTrue(patch_bot(enabled=True)["enabled"])
            yield

            self.assertTrue(first.started.wait(3))
            transport_class.assert_called_once_with(initial_token)
            self.assertFalse(patch_bot(enabled=False)["enabled"])
            yield

            # The request is still in flight across a second refresh.
            yield

            transport_class.assert_called_once_with(initial_token)
            finish_poll(first)
            self.assertTrue(patch_bot(enabled=True)["enabled"])
            yield

            self.assertTrue(restarted.started.wait(3))
            self.assertEqual(transport_class.call_args_list, [call(initial_token)] * 2)
            patch_bot(token=replacement_token)
            yield

            self.assertEqual(transport_class.call_args_list, [call(initial_token)] * 2)
            finish_poll(restarted)
            yield

            self.assertTrue(rotated.started.wait(3))
            self.assertEqual(
                transport_class.call_args_list,
                [call(initial_token), call(initial_token), call(replacement_token)],
            )
            stop.set()
            rotated.release.set()
            yield

        steps = exercise_controls()

        def advance_refresh(_interval):
            # Run edits between supervisor reads while the fake long polls are held.
            try:
                next(steps)
            except Exception:
                for poll in polls:
                    poll.release.set()
                raise
            return stop.is_set()

        with patch.object(stop, "wait", side_effect=advance_refresh):
            command._supervise([bot.pk], timeout=1, stop_event=stop)

        self.assertTrue(stop.is_set())
        self.assertFalse(rotated.thread.is_alive())
        handle_update.assert_not_called()
        self.assertEqual(stdout.getvalue().splitlines(), [
            "Waiting for an enabled Telegram bot with a usable token.",
            f"Telegram polling started for bot {bot.pk}.",
            f"Stopping Telegram polling for bot {bot.pk}: bot disabled, removed, or missing a usable token.",
            f"Telegram polling stopped for bot {bot.pk}.",
            f"Telegram polling started for bot {bot.pk}.",
            f"Telegram polling restart requested for bot {bot.pk}: token changed.",
            f"Telegram polling stopped for bot {bot.pk}.",
            f"Telegram polling started for bot {bot.pk}.",
            f"Telegram polling stopped for bot {bot.pk}.",
        ])
        logs = stdout.getvalue() + stderr.getvalue()
        self.assertNotIn(initial_token, logs)
        self.assertNotIn(replacement_token, logs)
