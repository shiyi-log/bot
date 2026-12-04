import traceback
from io import StringIO
from unittest.mock import call, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from botcore.crypto import encrypt_text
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

        with self.assertRaisesMessage(CommandError, "Telegram network is disabled"):
            call_command("run_bot", "--once", stdout=StringIO())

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
