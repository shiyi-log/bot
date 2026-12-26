"""验证停机恢复时周期提醒不会被纯历史批量容量吞掉。"""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase

from botcore.models import ReminderSelection, ShopAccount, ShopOrder, TelegramBotUser, TelegramUser
from botcore.subscriptions import reminder_delivery as delivery
from botcore.subscriptions.reminder_models import ReminderDelivery, ReminderPlan
from botcore.subscriptions.reminders import create_reminder
from botcore.tests.test_subscription_reminders import ReminderFixture


class ReminderPeriodicRecoveryTests(ReminderFixture, TestCase):
    def test_periodic_history_enters_current_window_beyond_history_capacity(self):
        ShopOrder.objects.filter(pk=self.order.pk).update(reminder_limit=103)
        # 让本测试只覆盖停机恢复，避免待生效订单先触发整组计划结转。
        ReminderSelection.objects.create(order=self.order, applied_at=self.start)
        stale_once = self.create("once", when=self.due, text="一次性历史")
        unprocessed_once = self.create("once", when=self.due, text="另一条一次性历史")
        template = self.create("daily", when=self.due, text="周期历史")
        ReminderPlan.objects.bulk_create([
            ReminderPlan(
                account=self.account,
                service=self.service,
                request_id=uuid4(),
                request_digest="test",
                kind=ReminderPlan.Kind.DAILY,
                next_at=self.due,
                ciphertext=template.ciphertext,
            )
            for _ in range(100)
        ])
        yesterday = self.due - timedelta(days=1)
        ReminderPlan.objects.update(next_at=yesterday)

        with patch.object(delivery, "MAX_BATCH", 1):
            counts = self.tick(self.due)

        self.assertEqual(counts[delivery.Status.SENT], 101)
        self.assertEqual(self.send.call_count, 101)
        self.assertEqual(stale_once.deliveries.get().status, delivery.Status.EXPIRED)
        self.assertFalse(unprocessed_once.deliveries.exists())
        self.assertEqual(
            ReminderDelivery.objects.filter(
                plan__kind=ReminderPlan.Kind.DAILY, status=delivery.Status.SENT,
            ).count(),
            101,
        )

    def test_history_budget_does_not_block_new_due_plan(self):
        ShopOrder.objects.filter(pk=self.order.pk).update(reminder_limit=1000)
        ReminderSelection.objects.create(order=self.order, applied_at=self.start)
        template = self.create("daily", when=self.due, text="历史模板")
        ReminderPlan.objects.bulk_create([
            ReminderPlan(
                account=self.account,
                service=self.service,
                request_id=uuid4(),
                request_digest="test",
                kind=ReminderPlan.Kind.DAILY,
                next_at=self.due,
                ciphertext=template.ciphertext,
            )
            for _ in range(250)
        ])

        other_user = TelegramUser.objects.create(telegram_id=2**53 + 2)
        TelegramBotUser.objects.create(
            bot=self.bot, user=other_user, private_seen=True, private_telegram_bot_id=self.bot.telegram_id,
        )
        other_account = ShopAccount.objects.create(
            bot=self.bot, user=other_user, telegram_bot_id=self.bot.telegram_id,
        )
        ShopOrder.objects.create(
            account=other_account,
            request_id=uuid4(),
            service=self.service,
            product=self.product,
            product_name=self.product.name,
            quantity=1,
            currency="TRX",
            unit_price_sun=1,
            total_sun=1,
            subscription_days=1,
            subscription_starts_at=self.start,
            subscription_expires_at=self.cutoff,
            reminder_limit=1,
            status="delivered",
            created_at=self.start,
            delivered_at=self.start,
        )
        fresh = create_reminder(
            other_account.pk,
            self.service.pk,
            request_id=uuid4(),
            kind="once",
            next_at=self.due + timedelta(seconds=4),
            text="实时提醒",
        )

        self.clock.return_value = self.due + timedelta(seconds=3)
        original_prepare = delivery._prepare

        def slow_history(plan_id, *args, **kwargs):
            result = original_prepare(plan_id, *args, **kwargs)
            if plan_id != fresh.pk:
                self.clock.return_value += timedelta(milliseconds=20)
            return result

        with patch.object(delivery, "_prepare", side_effect=slow_history):
            delivery.deliver_reminder_batch()

        fresh.refresh_from_db()
        self.assertEqual(fresh.deliveries.get().status, delivery.Status.SENT)
        self.assertEqual(self.send.call_count, 1)

    def test_history_budget_includes_pending_term_work_before_recovery(self):
        ShopOrder.objects.filter(pk=self.order.pk).update(reminder_limit=1000)
        ReminderSelection.objects.create(order=self.order, applied_at=self.start)
        template = self.create("daily", when=self.due, text="历史模板")
        ReminderPlan.objects.bulk_create([
            ReminderPlan(
                account=self.account,
                service=self.service,
                request_id=uuid4(),
                request_digest="test",
                kind=ReminderPlan.Kind.DAILY,
                next_at=self.due,
                ciphertext=template.ciphertext,
            )
            for _ in range(250)
        ])

        other_user = TelegramUser.objects.create(telegram_id=2**53 + 3)
        TelegramBotUser.objects.create(
            bot=self.bot, user=other_user, private_seen=True, private_telegram_bot_id=self.bot.telegram_id,
        )
        other_account = ShopAccount.objects.create(
            bot=self.bot, user=other_user, telegram_bot_id=self.bot.telegram_id,
        )
        pending_order = ShopOrder.objects.create(
            account=other_account,
            request_id=uuid4(),
            service=self.service,
            product=self.product,
            product_name=self.product.name,
            quantity=1,
            currency="TRX",
            unit_price_sun=1,
            total_sun=1,
            subscription_days=1,
            subscription_starts_at=self.start,
            subscription_expires_at=self.cutoff,
            reminder_limit=1,
            status="delivered",
            created_at=self.start,
            delivered_at=self.start,
        )
        fresh = create_reminder(
            other_account.pk,
            self.service.pk,
            request_id=uuid4(),
            kind="once",
            next_at=self.due + timedelta(seconds=4),
            text="实时提醒",
        )
        # 让本轮的结转工作在历史恢复之前实际执行，模拟慢速待生效套餐处理。
        ReminderSelection.objects.filter(order=pending_order).delete()

        self.clock.return_value = self.due + timedelta(seconds=3)
        original_switch = delivery._switch
        original_prepare = delivery._prepare

        def slow_switch(*args, **kwargs):
            result = original_switch(*args, **kwargs)
            self.clock.return_value += delivery.HISTORY_BUDGET + timedelta(milliseconds=100)
            return result

        def slow_history(plan_id, *args, **kwargs):
            result = original_prepare(plan_id, *args, **kwargs)
            if plan_id != fresh.pk:
                self.clock.return_value += timedelta(milliseconds=20)
            return result

        with patch.object(delivery, "_switch", side_effect=slow_switch), patch.object(
            delivery, "_prepare", side_effect=slow_history,
        ):
            delivery.deliver_reminder_batch()

        fresh.refresh_from_db()
        self.assertEqual(fresh.deliveries.get().status, delivery.Status.SENT)
        self.assertEqual(
            ReminderDelivery.objects.filter(
                plan__account=self.account, plan__kind=ReminderPlan.Kind.DAILY,
            ).count(),
            0,
        )
        self.assertEqual(self.send.call_count, 1)

    def test_budget_recovery_keeps_unscanned_periodic_trigger_in_window(self):
        ShopOrder.objects.filter(pk=self.order.pk).update(reminder_limit=5)
        ReminderSelection.objects.create(order=self.order, applied_at=self.start)
        historical = self.create("daily", when=self.due, text="历史模板")
        unscanned = self.create("daily", when=self.due, text="未扫描模板")
        ReminderPlan.objects.filter(pk__in=[historical.pk, unscanned.pk]).update(
            next_at=self.due - timedelta(days=1),
        )

        self.clock.return_value = self.due - timedelta(seconds=1)
        original_prepare = delivery._prepare
        delayed = False

        def slow_first(plan_id, *args, **kwargs):
            nonlocal delayed
            result = original_prepare(plan_id, *args, **kwargs)
            if plan_id == historical.pk and not delayed:
                delayed = True
                self.clock.return_value += delivery.HISTORY_BUDGET + timedelta(milliseconds=100)
            return result

        with patch.object(delivery, "_prepare", side_effect=slow_first):
            delivery.deliver_reminder_batch()

        unscanned.refresh_from_db()
        self.assertFalse(unscanned.deliveries.exists())
        self.assertEqual(self.send.call_count, 1)

        self.clock.return_value += timedelta(milliseconds=100)
        delivery.deliver_reminder_batch()

        unscanned.refresh_from_db()
        self.assertTrue(unscanned.deliveries.filter(status=delivery.Status.SENT).exists())
        self.assertEqual(self.send.call_count, 2)
