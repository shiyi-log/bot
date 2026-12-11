import json
from datetime import timedelta
from io import BytesIO, StringIO
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from uuid import uuid4

from django.core.management import CommandError, call_command
from django.test import TestCase
from django.utils import timezone

from botcore.bot.transport import (
    TelegramBotAPITransport,
    TelegramBotIdentity,
    TelegramCredentialsRejected,
    TelegramRateLimited,
    TelegramReplyRejected,
)
from botcore.bot.tron_notification_delivery import TronNotificationDelivery
from botcore.crypto import encrypt_text
from botcore.models import TelegramBot, TelegramUser, TronAddress, TronNotification, TronSubscription


class TronNotificationDeliveryTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.enterContext(patch("botcore.bot.tron_notification_delivery.timezone.now", side_effect=lambda: self.now))
        self.token = "101:synthetic-private-token"
        self.bot = TelegramBot.objects.create(
            name="Test bot", enabled=True, telegram_id=101, token_ciphertext=encrypt_text(self.token),
        )
        self.user = TelegramUser.objects.create(telegram_id=483572999)
        self.address = TronAddress.objects.create(address="TLa2f6VPqDgRE67v1736s7bJ8Ray5wYjU7")
        self.subscription = TronSubscription.objects.create(
            bot=self.bot, telegram_bot_id=101, user=self.user, address=self.address,
            transfer_started_at=self.now - timedelta(minutes=2),
            resource_started_at=self.now - timedelta(minutes=2),
        )
        self.transport = Mock()
        self.transport.get_me.return_value = TelegramBotIdentity(101, "Test bot", None)
        self.factory = Mock(return_value=self.transport)
        self.delivery = TronNotificationDelivery(self.factory)

    def enqueue(self, source_id=1, kind=TronNotification.Kind.TRANSFER, subscription=None, observed_at=None):
        return TronNotification.objects.create(
            subscription=subscription or self.subscription, kind=kind, source_id=source_id,
            observed_at=observed_at or self.now - timedelta(minutes=1), text="私聊监控提醒",
            next_attempt_at=self.now,
        )

    def deliver(self):
        return self.delivery.deliver_batch(stopping=lambda: False)

    def test_only_one_verified_profile_per_batch_and_no_repeat_after_success(self):
        first = self.enqueue()
        self.enqueue(kind=TronNotification.Kind.RESOURCE)

        self.assertEqual(self.deliver()["sent"], 2)
        self.assertEqual(self.deliver()["sent"], 0)
        self.factory.assert_called_once_with(self.token)
        self.transport.get_me.assert_called_once_with()
        self.assertEqual(self.transport.send_message.call_count, 2)
        self.transport.send_message.assert_called_with(self.user.telegram_id, first.text)
        first.refresh_from_db()
        self.assertEqual(first.status, TronNotification.Status.SENT)
        self.assertEqual(first.attempts, 1)
        self.assertEqual(first.finished_at, self.now)
        self.assertIsNone(first.lease_id)

    def test_pending_notifications_use_the_latest_private_remark_without_changing_the_queue(self):
        first = self.enqueue()
        second = self.enqueue(kind=TronNotification.Kind.RESOURCE)
        other_user = TelegramUser.objects.create(telegram_id=42)
        other_subscription = TronSubscription.objects.create(
            bot=self.bot, telegram_bot_id=101, user=other_user, address=self.address,
            transfer_started_at=self.subscription.transfer_started_at,
        )
        other = self.enqueue(subscription=other_subscription)
        old_remark = "旧备注"
        current_remark = "新备注 _*<b>原样</b>*_"
        TronSubscription.objects.filter(pk=self.subscription.pk).update(remark=old_remark)

        def get_profile():
            TronSubscription.objects.filter(pk=self.subscription.pk).update(remark=current_remark)
            return TelegramBotIdentity(101, "Test bot", None)

        self.transport.get_me.side_effect = get_profile
        self.assertEqual(self.deliver()["sent"], 3)
        sent_messages = [sent.args for sent in self.transport.send_message.call_args_list]
        self.assertEqual(sent_messages.count((self.user.telegram_id, f"{first.text}\n地址备注：{current_remark}")), 2)
        self.assertIn((other_user.telegram_id, other.text), sent_messages)
        for pending in (first, second, other):
            pending.refresh_from_db()
            self.assertEqual(pending.text, "私聊监控提醒")

    def test_expired_claim_is_recoverable_and_nested_worker_cannot_send(self):
        notification = self.enqueue()
        old_lease = uuid4()
        TronNotification.objects.filter(pk=notification.pk).update(
            lease_id=old_lease, lease_until=self.now + timedelta(seconds=1),
        )
        self.assertEqual(self.deliver()["sent"], 0)
        self.transport.get_me.assert_not_called()

        self.now += timedelta(seconds=2)

        def get_profile():
            self.assertEqual(self.deliver()["sent"], 0)
            return TelegramBotIdentity(101, "Test bot", None)

        self.transport.get_me.side_effect = get_profile
        self.assertEqual(self.deliver()["sent"], 1)
        self.transport.send_message.assert_called_once()

    def test_lease_stolen_during_get_me_leaves_the_new_claim_intact(self):
        notification = self.enqueue()
        other_lease = uuid4()

        def get_profile():
            TronNotification.objects.filter(pk=notification.pk).update(
                lease_id=other_lease, lease_until=self.now + timedelta(minutes=5),
            )
            return TelegramBotIdentity(101, "Test bot", None)

        self.transport.get_me.side_effect = get_profile
        self.assertEqual(self.deliver()["skipped"], 1)
        self.transport.send_message.assert_not_called()
        notification.refresh_from_db()
        self.assertEqual(notification.lease_id, other_lease)

    def test_pause_keeps_pending_and_disabled_mode_is_cancelled(self):
        notification = self.enqueue()
        TelegramBot.objects.filter(pk=self.bot.pk).update(enabled=False)
        self.assertEqual(self.deliver()["sent"], 0)
        self.transport.get_me.assert_not_called()
        notification.refresh_from_db()
        self.assertEqual(notification.status, TronNotification.Status.PENDING)

        TronSubscription.objects.filter(pk=self.subscription.pk).update(transfer_started_at=None)
        self.assertEqual(self.deliver()["cancelled"], 1)
        self.transport.get_me.assert_not_called()
        notification.refresh_from_db()
        self.assertEqual(notification.status, TronNotification.Status.CANCELLED)

    def test_address_and_mode_start_cutoff_are_checked_again_after_profile_lookup(self):
        old_event = self.enqueue(observed_at=self.subscription.transfer_started_at)
        new_event = self.enqueue(source_id=2)

        def get_profile():
            TronAddress.objects.filter(pk=self.address.pk).update(enabled=False)
            return TelegramBotIdentity(101, "Test bot", None)

        self.transport.get_me.side_effect = get_profile
        self.assertEqual(self.deliver()["cancelled"], 2)
        self.transport.get_me.assert_called_once()
        self.transport.send_message.assert_not_called()
        self.assertEqual(
            TronNotification.objects.filter(pk__in=[old_event.pk, new_event.pk], status="cancelled").count(), 2,
        )

    def test_current_token_is_rechecked_before_sending_and_new_identity_cancels(self):
        notification = self.enqueue()
        rotated_token = "202:synthetic-rotated-token"

        def get_profile():
            TelegramBot.objects.filter(pk=self.bot.pk).update(token_ciphertext=encrypt_text(rotated_token))
            return TelegramBotIdentity(101, "Test bot", None)

        self.transport.get_me.side_effect = get_profile
        self.assertEqual(self.deliver()["deferred"], 1)
        notification.refresh_from_db()
        self.assertEqual(notification.attempts, 0)
        self.transport.get_me.side_effect = None
        self.transport.get_me.return_value = TelegramBotIdentity(202, "Other test bot", None)
        self.assertEqual(self.deliver()["cancelled"], 1)
        self.factory.assert_called_with(rotated_token)
        self.transport.send_message.assert_not_called()

    def test_rate_limit_persists_per_bot_and_keeps_attempt_budget(self):
        first = self.enqueue()
        second = self.enqueue(source_id=2)
        self.transport.send_message.side_effect = TelegramRateLimited(75)
        self.assertEqual(self.deliver()["deferred"], 2)
        self.transport.send_message.assert_called_once()
        retry_at = self.now + timedelta(seconds=75)
        self.bot.refresh_from_db()
        first.refresh_from_db()
        self.assertEqual(self.bot.tron_notification_retry_at, retry_at)
        self.assertEqual(first.next_attempt_at, retry_at)
        self.assertEqual(first.attempts, 0)

        self.transport.send_message.reset_mock(side_effect=True)
        self.delivery = TronNotificationDelivery(self.factory)
        self.now += timedelta(seconds=74)
        self.assertEqual(self.deliver()["sent"], 0)
        self.transport.send_message.assert_not_called()
        self.now = retry_at
        self.assertEqual(self.deliver()["sent"], 2)
        second.refresh_from_db()
        self.assertEqual(second.attempts, 1)

    def test_rejected_credentials_keep_queue_pending_until_rechecked(self):
        first = self.enqueue()
        second = self.enqueue(source_id=2)
        self.transport.get_me.side_effect = HTTPError(
            "https://api.example.test/old-token", 401, "private response", None, None,
        )
        self.assertEqual(self.deliver()["deferred"], 2)
        self.transport.get_me.assert_called_once()
        self.transport.send_message.assert_not_called()
        first.refresh_from_db()
        self.assertEqual(first.status, TronNotification.Status.PENDING)
        self.assertEqual(first.attempts, 0)
        self.assertEqual(first.next_attempt_at, self.now + timedelta(seconds=300))

        renewed_token = "101:synthetic-renewed-token"
        TelegramBot.objects.filter(pk=self.bot.pk).update(token_ciphertext=encrypt_text(renewed_token))
        self.transport.get_me.side_effect = None
        self.now += timedelta(seconds=300)
        self.transport.send_message.side_effect = TelegramCredentialsRejected()
        self.assertEqual(self.deliver()["deferred"], 2)
        self.factory.assert_called_with(renewed_token)
        first.refresh_from_db()
        self.assertEqual(first.attempts, 0)

        self.now += timedelta(seconds=300)
        self.transport.send_message.side_effect = None
        self.assertEqual(self.deliver()["sent"], 2)
        second.refresh_from_db()
        self.assertEqual(second.attempts, 1)

    def test_unknown_outcomes_retry_four_times_and_terminal_rejections_do_not_retry(self):
        notification = self.enqueue()
        self.transport.send_message.side_effect = TimeoutError("private request detail")
        for attempt, delay in enumerate((30, 60, 120, 240), start=1):
            with self.subTest(attempt=attempt):
                self.assertEqual(self.deliver()["retried"], 1)
                notification.refresh_from_db()
                self.assertEqual(notification.attempts, attempt)
                self.assertEqual(notification.next_attempt_at, self.now + timedelta(seconds=delay))
                self.assertEqual(self.deliver()["retried"], 0)
                self.now = notification.next_attempt_at

        self.assertEqual(self.deliver()["failed"], 1)
        notification.refresh_from_db()
        self.assertEqual(notification.attempts, 5)
        self.assertEqual(notification.status, TronNotification.Status.FAILED)

        for code in (400, 403):
            with self.subTest(code=code):
                rejection = self.enqueue(source_id=code)
                self.transport.send_message.side_effect = TelegramReplyRejected(code)
                self.assertEqual(self.deliver()["failed"], 1)
                rejection.refresh_from_db()
                self.assertEqual(rejection.attempts, 1)
                self.assertEqual(rejection.status, TronNotification.Status.FAILED)

    def test_command_network_gate_closes_before_constructing_worker(self):
        with (
            patch.dict("os.environ", {"ENABLE_TELEGRAM_NETWORK": "0"}),
            patch("botcore.management.commands.deliver_tron_notifications.TronNotificationDelivery") as delivery,
            self.assertRaisesMessage(CommandError, "ENABLE_TELEGRAM_NETWORK=1"),
        ):
            call_command("deliver_tron_notifications", "--once", stdout=StringIO())
        delivery.assert_not_called()

    def test_once_runs_one_batch_and_logs_only_counts(self):
        notification = self.enqueue()
        remark = "仅投递给订阅者的测试备注"
        TronSubscription.objects.filter(pk=self.subscription.pk).update(remark=remark)
        output = StringIO()
        self.transport.send_message.side_effect = HTTPError(
            f"https://api.example.test/bot{self.token}", 502, "private response", None, None,
        )
        with (
            patch.dict("os.environ", {"ENABLE_TELEGRAM_NETWORK": "1"}),
            patch("botcore.bot.tron_notification_delivery.TelegramBotAPITransport", return_value=self.transport),
        ):
            call_command("deliver_tron_notifications", "--once", stdout=output)
        logged = output.getvalue()
        self.assertIn("信息 [Telegram] 本批 TRON 通知投递已结束。", logged)
        self.assertIn("已安排重试=1", logged)
        for value in (self.token, str(self.user.telegram_id), "private response", notification.text, remark):
            self.assertNotIn(value, logged)


class TelegramDeliveryTransportTests(TestCase):
    def test_http_429_uses_bounded_response_and_does_not_retain_the_url(self):
        transport = TelegramBotAPITransport("synthetic-private-token", send_timeout=10)
        response = HTTPError(
            transport.base_url, 429, "private response", None,
            BytesIO(b'{"ok": false, "parameters": {"retry_after": 67}, "description": "private body"}'),
        )
        with patch("botcore.bot.transport.urllib.request.urlopen", side_effect=response) as opener:
            with self.assertRaises(TelegramRateLimited) as raised:
                transport.send_message(42, "Private content")
        self.assertEqual(raised.exception.retry_after, 67)
        self.assertEqual(raised.exception.code, 429)
        self.assertEqual(raised.exception.geturl(), "")
        self.assertNotIn("private", str(raised.exception))
        self.assertEqual(opener.call_args.kwargs["timeout"], 10)

    def test_api_429_accepts_only_positive_safe_retry_intervals(self):
        transport = TelegramBotAPITransport("synthetic-private-token")
        for value in (None, True, "60", 0, -1):
            with (
                self.subTest(value=value),
                patch(
                    "botcore.bot.transport.urllib.request.urlopen",
                    return_value=BytesIO(json.dumps({
                        "ok": False, "error_code": 429, "parameters": {"retry_after": value},
                    }).encode()),
                ),
                self.assertRaises(TelegramRateLimited) as raised,
            ):
                transport.get_me()
            self.assertEqual(raised.exception.retry_after, 30)

    def test_api_401_exposes_only_the_sanitized_credential_failure(self):
        transport = TelegramBotAPITransport("synthetic-private-token")
        response = BytesIO(b'{"ok": false, "error_code": 401, "description": "private error"}')
        with (
            patch("botcore.bot.transport.urllib.request.urlopen", return_value=response),
            self.assertRaisesMessage(TelegramCredentialsRejected, "Telegram API request failed: getMe") as raised,
        ):
            transport.get_me()
        self.assertNotIn("private", str(raised.exception))
