"""实际执行传输器的最终许可检查，仅在 HTTP 出口模拟回执和耗时。"""

from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qs
from uuid import uuid4

from django.test import TestCase

from botcore.bot.transport import TelegramBotAPITransport
from botcore.crypto import encrypt_text
from botcore.models import (
    ShopAccount, ShopOrder, ShopProduct, SubscriptionService, TelegramBot, TelegramBotUser, TelegramUser,
)
from botcore.subscriptions import reminder_delivery as delivery
from botcore.subscriptions.reminders import MAX_POLL_GAP, create_reminder, select_reminders
from botcore.tests.test_subscription_reminders import ReminderFixture


class ReminderBatchProgressTests(ReminderFixture, TestCase):
    delay = timedelta(milliseconds=1100)
    response = b'{"ok":false,"error_code":403}'

    def setUp(self):
        super().setUp()
        self.attempts = []
        self.enterContext(patch("urllib.request.urlopen", side_effect=self.respond))
        self.enterContext(patch.object(delivery, "TelegramBotAPITransport", TelegramBotAPITransport))

    def respond(self, url, *, data, timeout):
        if url.endswith("/getMe"):
            if "/bot301:" in url:
                return BytesIO(b'{"ok":true,"result":{"id":301,"is_bot":true,"first_name":"A"}}')
            self.assertIn("/bot302:", url)
            return BytesIO(b'{"ok":true,"result":{"id":302,"is_bot":true,"first_name":"B"}}')
        self.assertTrue(url.endswith("/sendMessage"))
        chat_id = int(parse_qs(data.decode())["chat_id"][0])
        self.attempts.append((chat_id, self.clock.return_value))
        if chat_id == self.user.telegram_id:
            self.assertIn("/bot301:", url)
            self.clock.return_value += self.delay
            return BytesIO(self.response)
        self.assertIn("/bot302:", url)
        return BytesIO(b'{"ok":true,"result":{"message_id":73}}')

    def other_bot_plan(self):
        bot = TelegramBot.objects.create(
            telegram_id=302, enabled=True, name="另一台", token_ciphertext=encrypt_text("302:simulated"),
        )
        user = TelegramUser.objects.create(telegram_id=432)
        TelegramBotUser.objects.create(bot=bot, user=user, private_seen=True, private_telegram_bot_id=302)
        account = ShopAccount.objects.create(bot=bot, user=user, telegram_bot_id=302)
        service = SubscriptionService.objects.create(
            bot=bot, telegram_bot_id=302, kind="reminder", key="alarm", name="提醒",
        )
        product = ShopProduct.objects.create(
            bot=bot, name="日卡", currency="TRX", price_sun=1, subscription_days=1, reminder_limit=1, service=service,
        )
        ShopOrder.objects.create(
            account=account, request_id=uuid4(), service=service, product=product, product_name=product.name,
            quantity=1, currency="TRX", unit_price_sun=1, total_sun=1, subscription_days=1,
            subscription_starts_at=self.start, subscription_expires_at=self.cutoff,
            reminder_limit=1, status="delivered", created_at=self.start, delivered_at=self.start,
        )
        return create_reminder(
            account.pk, service.pk, request_id=uuid4(), kind="once", next_at=self.due, text="另一台的提醒",
        )

    def test_consecutive_slow_rejections_do_not_skip_next_bot(self):
        first, second = self.create("once"), self.create("once")
        third = self.other_bot_plan()
        counts = self.tick(self.due)
        self.assertEqual((counts["failed"], counts["sent"], counts["missed"]), (2, 1, 0))
        self.tick(self.clock.return_value)
        self.assertEqual(self.attempts, [
            (self.user.telegram_id, self.due), (self.user.telegram_id, self.due + self.delay),
            (432, self.due + 2 * self.delay),
        ])
        for plan, (_, started) in zip((first, second, third), self.attempts, strict=True):
            receipt = plan.deliveries.get()
            self.assertEqual(receipt.requested_at, started)
            self.assertIsNone(receipt.reserved_version)
            self.assertEqual(receipt.status, "sent" if plan == third else "failed")
        self.assertEqual(third.deliveries.get().message_id, 73)

    def test_unknown_results_count_as_attempts_without_replay(self):
        self.response = b'{"ok":false,"error_code":500}'
        first, second = self.create("once"), self.create("once")
        self.other_bot_plan()
        counts = self.tick(self.due)
        self.assertEqual((counts["unknown"], counts["sent"], counts["missed"]), (2, 1, 0))
        self.tick(self.clock.return_value)
        self.assertEqual(len(self.attempts), 3)
        for plan in (first, second):
            self.assertEqual(plan.deliveries.get().status, "unknown")

    def test_success_keeps_final_dispatch_time_after_slow_permission_check(self):
        self.response = b'{"ok":true,"result":{"message_id":31}}'
        first = self.create("once")
        self.other_bot_plan()
        permitted = delivery._permitted

        def slow_check(plan, token, tick, *, dispatch_id=None):
            if dispatch_id is not None and plan == first:
                self.clock.return_value += self.delay
            return permitted(plan, token, tick, dispatch_id=dispatch_id)

        with patch.object(delivery, "_permitted", side_effect=slow_check):
            self.assertEqual(self.tick(self.due)["sent"], 2)
        self.assertEqual(self.attempts, [
            (self.user.telegram_id, self.due + self.delay), (432, self.due + 2 * self.delay),
        ])

    def test_late_rejection_does_not_extend_dispatch_window(self):
        self.delay = MAX_POLL_GAP + timedelta(microseconds=1)
        first, next_plan = self.create("once"), self.create("once")
        counts = self.tick(self.due)
        self.assertEqual((counts["failed"], counts["missed"]), (1, 1))
        self.assertEqual(self.attempts, [(self.user.telegram_id, self.due)])
        self.assertEqual(first.deliveries.get().requested_at, self.due)
        self.assertIsNone(next_plan.deliveries.get().requested_at)

    def test_stall_during_final_permission_commit_skips_without_issuing_request(self):
        first, later = self.create("once"), self.create("once")
        permitted = delivery._permitted

        def slow_commit(plan, token, tick, *, dispatch_id=None):
            allowed = permitted(plan, token, tick, dispatch_id=dispatch_id)
            if dispatch_id is not None and plan == first:
                self.clock.return_value += MAX_POLL_GAP + timedelta(microseconds=1)
            return allowed

        with patch.object(delivery, "_permitted", side_effect=slow_commit):
            self.assertEqual(self.tick(self.due)["missed"], 2)
        self.tick(self.clock.return_value)
        self.assertEqual(self.attempts, [])
        for plan in (first, later):
            self.assertIsNone(plan.deliveries.get().requested_at)

    def test_final_permission_denial_is_not_dispatch_progress(self):
        first, denied, later = self.create("once"), self.create("once"), self.create("once")
        permitted = delivery._permitted

        def deny_second(plan, token, tick, *, dispatch_id=None):
            if dispatch_id is not None and plan == denied:
                self.clock.return_value += self.delay
                return False
            return permitted(plan, token, tick, dispatch_id=dispatch_id)

        with patch.object(delivery, "_permitted", side_effect=deny_second):
            counts = self.tick(self.due)
        self.assertEqual((counts["failed"], counts["missed"]), (1, 2))
        self.assertEqual(self.attempts, [(self.user.telegram_id, self.due)])
        self.assertEqual(first.deliveries.get().status, "failed")
        for plan in (denied, later):
            self.assertIsNone(plan.deliveries.get().requested_at)

    def tick_across_commit(self, first, *, gap=timedelta(0), open_menu=False):
        # 模拟最后的许可事务已提交，传输器收到其结果时刚进入下一时段。
        self.response = b'{"ok":true,"result":{"message_id":31}}'
        self.delay = timedelta(0)
        permitted = delivery._permitted

        def slow_commit(plan, token, tick, *, dispatch_id=None):
            allowed = permitted(plan, token, tick, dispatch_id=dispatch_id)
            if dispatch_id is not None and plan == first and self.clock.return_value < self.cutoff:
                self.clock.return_value = self.cutoff + gap
                if open_menu:
                    self.state()
            return allowed

        with patch.object(delivery, "_permitted", side_effect=slow_commit):
            counts = self.tick(first.next_at)
        self.tick(self.clock.return_value)
        self.assertIsNone(first.deliveries.get().reserved_version)
        return counts

    def test_final_commit_at_expiry_blocks_request(self):
        first = self.create("once", when=self.cutoff - timedelta(milliseconds=500))
        self.assertEqual(self.tick_across_commit(first)["expired"], 1)
        self.assertEqual(self.attempts, [])
        self.assertIsNone(first.deliveries.get().requested_at)

    def test_final_commit_cannot_cross_one_microsecond_gap(self):
        gap = timedelta(microseconds=1)
        self.term(self.cutoff + gap, 5)
        first = self.create("weekly", when=self.cutoff - timedelta(milliseconds=500))
        self.assertEqual(self.tick_across_commit(first, gap=gap)["expired"], 1)
        self.assertEqual(self.attempts, [])
        self.assertIsNone(first.deliveries.get().requested_at)

    def test_final_commit_across_continuous_renewal_sends_only_once(self):
        self.term(self.cutoff, 5)
        first = self.create("daily", when=self.cutoff - timedelta(milliseconds=500))
        self.assertEqual(self.tick_across_commit(first)["sent"], 1)
        self.assertEqual(self.attempts, [(self.user.telegram_id, self.cutoff)])

    def test_final_commit_across_downgrade_respects_buyer_selection(self):
        renewal = self.term(self.cutoff, 1)
        first = self.create("once", when=self.cutoff - timedelta(milliseconds=500))
        second = self.create("daily", when=first.next_at)
        select_reminders(*self.scope, order_id=renewal.pk, plan_ids=[second.pk], version=0)
        self.assertEqual(self.tick_across_commit(first)["sent"], 1)
        self.assertEqual(self.attempts, [(self.user.telegram_id, self.cutoff)])
        first.refresh_from_db()
        self.assertEqual(first.pause_reason, "quota")
        self.assertIsNone(first.deliveries.get().requested_at)
        self.assertEqual(second.deliveries.get().status, "sent")

    def test_final_commit_across_downgrade_sorts_claim_by_original_time(self):
        self.term(self.cutoff, 1)
        first = self.create("weekly", when=self.cutoff - timedelta(milliseconds=500))
        second = self.create("daily", when=first.next_at)
        self.assertEqual(self.tick_across_commit(first)["sent"], 1)
        self.assertEqual(self.attempts, [(self.user.telegram_id, self.cutoff)])
        self.assertEqual(first.deliveries.get().status, "sent")
        second.refresh_from_db()
        self.assertEqual(second.pause_reason, "quota")

    def test_final_commit_does_not_bypass_downgrade_already_applied_by_menu(self):
        renewal = self.term(self.cutoff, 1)
        first = self.create("once", when=self.cutoff - timedelta(milliseconds=500))
        second = self.create("daily", when=self.cutoff + timedelta(minutes=1))
        select_reminders(*self.scope, order_id=renewal.pk, plan_ids=[second.pk], version=0)
        self.assertEqual(self.tick_across_commit(first, open_menu=True)["sent"], 0)
        self.assertEqual(self.attempts, [])
        self.assertIsNone(first.deliveries.get().requested_at)
        self.assertEqual(self.tick(second.next_at)["sent"], 1)
