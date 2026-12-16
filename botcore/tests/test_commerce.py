import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.db import IntegrityError, OperationalError, connections, transaction
from django.test import TestCase, TransactionTestCase

from botcore.commerce.models import (
    MAX_SUBSCRIPTION_DAYS, ShopAccount, ShopLedgerEntry, ShopOrder, ShopProduct, ShopSubscription,
)
from botcore.commerce.services import (
    MAX_AMOUNT_SUN,
    MAX_QUANTITY,
    ShopError,
    ShopOwner,
    credit_balance,
    format_sun,
    get_order,
    list_orders,
    list_subscriptions,
    mark_order_delivered,
    place_order,
    shop_summary,
)
from botcore.models import TelegramBot, TelegramUser


class CommerceTests(TestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="商城")
        self.user = TelegramUser.objects.create(telegram_id=9007199254740993)
        self.owner = ShopOwner(self.bot.pk, 128, self.user.telegram_id)
        self.product = ShopProduct.objects.create(
            bot=self.bot, name="基础套餐", currency="USDT", price_sun=1_200_001, stock=3,
        )

    def credit(self, currency, amount_sun, reference):
        return credit_balance(self.owner, currency=currency, amount_sun=amount_sun, reference=reference)

    def order(self, request_id, quantity=2):
        return place_order(
            self.owner, product_id=self.product.pk, quantity=quantity, expected_product_name=self.product.name,
            expected_currency=self.product.currency,
            expected_price_sun=self.product.price_sun, request_id=request_id,
        )

    def test_credit_is_exact_and_replay_cannot_credit_another_shop_or_currency(self):
        self.assertEqual(shop_summary(self.owner).usdt_balance_sun, 0)
        self.assertFalse(ShopAccount.objects.exists())
        credit = self.credit("USDT", 5_000_001, "transfer-1")
        self.assertEqual(self.credit("USDT", 5_000_001, "transfer-1").pk, credit.pk)
        self.credit("TRX", 50_000_000, "transfer-2")
        other_identity = ShopOwner(self.bot.pk, 456, self.user.telegram_id)
        with self.assertRaisesRegex(ShopError, "已用于其他"):
            credit_balance(other_identity, currency="USDT", amount_sun=5_000_001, reference="transfer-1")
        with self.assertRaisesRegex(ShopError, "已用于其他"):
            self.credit("TRX", 5_000_001, "transfer-1")

        summary = shop_summary(self.owner)
        self.assertEqual(summary.usdt_balance_sun, 5_000_001)
        self.assertEqual(summary.trx_balance_sun, 50_000_000)
        self.assertEqual(ShopLedgerEntry.objects.count(), 2)
        self.assertEqual(ShopAccount.objects.count(), 1)
        self.assertEqual(format_sun(MAX_AMOUNT_SUN), "9223372036854.775807")
        self.assertEqual(format_sun(-1), "-0.000001")
        self.assertEqual(format_sun(12_000_000), "12")

    def test_order_replay_uses_snapshot_and_is_owner_scoped(self):
        self.credit("USDT", 4_000_000, "balance-credit")
        request_id = uuid4()
        order = self.order(request_id)
        ShopProduct.objects.filter(pk=self.product.pk).update(name="新商品名", price_sun=1, enabled=False)
        self.assertEqual(self.order(request_id).pk, order.pk)
        with self.assertRaisesRegex(ShopError, "已用于其他"):
            self.order(request_id, quantity=1)
        with self.assertRaisesRegex(ShopError, "已下架"):
            self.order(uuid4(), quantity=1)
        self.assertEqual(order.product_name, "基础套餐")
        self.assertEqual(order.subscription_days, 0)
        self.assertIsNone(order.subscription_starts_at)
        self.assertIsNone(order.subscription_expires_at)
        self.assertFalse(ShopSubscription.objects.exists())
        self.assertEqual(order.total_sun, 2_400_002)
        self.assertEqual(order.ledger_entry.amount_sun, -2_400_002)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 1)
        self.assertEqual(shop_summary(self.owner).usdt_balance_sun, 1_599_998)
        self.assertEqual(shop_summary(self.owner).order_count, 1)
        stranger = TelegramUser.objects.create(telegram_id=187)
        replacement = ShopOwner(self.bot.pk, 456, self.user.telegram_id)
        other_shop = ShopOwner(TelegramBot.objects.create(name="另一商城").pk, 128, self.user.telegram_id)
        for non_owner in (ShopOwner(self.bot.pk, 128, stranger.telegram_id), replacement, other_shop):
            with self.subTest(non_owner=non_owner):
                self.assertIsNone(get_order(non_owner, order.public_id))
                self.assertEqual(list_orders(non_owner).count(), 0)
                self.assertEqual(shop_summary(non_owner).usdt_balance_sun, 0)

    def test_order_ledger_failure_rolls_back_charge_inventory_and_order(self):
        self.credit("USDT", 5_000_000, "balance-credit")
        request_id = uuid4()
        with patch.object(ShopLedgerEntry.objects, "create", side_effect=RuntimeError("ledger unavailable")):
            with self.assertRaisesRegex(RuntimeError, "ledger unavailable"):
                self.order(request_id)
        self.assertEqual(ShopOrder.objects.count(), 0)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 3)
        self.assertEqual(shop_summary(self.owner).usdt_balance_sun, 5_000_000)
        self.assertEqual(self.order(request_id).status, ShopOrder.Status.PAID)

    def test_price_change_and_wrong_currency_preserve_balance_and_stock(self):
        self.credit("TRX", MAX_AMOUNT_SUN, "trx-credit")
        with self.assertRaisesRegex(ShopError, "储值余额不足"):
            self.order(uuid4())
        self.credit("USDT", 5_000_000, "usdt-credit")
        ShopProduct.objects.filter(pk=self.product.pk).update(price_sun=1)
        with self.assertRaisesRegex(ShopError, "价格已更新"):
            self.order(uuid4())
        ShopProduct.objects.filter(pk=self.product.pk).update(name="另一套餐", price_sun=self.product.price_sun)
        with self.assertRaisesRegex(ShopError, "商品名称已更新"):
            self.order(uuid4())
        self.assertEqual(shop_summary(self.owner).trx_balance_sun, MAX_AMOUNT_SUN)
        self.assertEqual(shop_summary(self.owner).usdt_balance_sun, 5_000_000)
        self.assertEqual(ShopProduct.objects.get(pk=self.product.pk).stock, 3)
        self.assertFalse(ShopOrder.objects.exists())

    def test_mark_order_delivered_only_in_its_store_and_preserves_timestamp(self):
        self.credit("USDT", 5_000_000, "balance-credit")
        order = self.order(uuid4())
        with self.assertRaisesRegex(ShopError, "未找到"):
            mark_order_delivered(bot_id=self.bot.pk + 1, public_id=order.public_id)
        delivered = mark_order_delivered(bot_id=self.bot.pk, public_id=order.public_id)
        replay = mark_order_delivered(bot_id=self.bot.pk, public_id=order.public_id)
        self.assertEqual(delivered.status, ShopOrder.Status.DELIVERED)
        self.assertIsNotNone(delivered.delivered_at)
        self.assertEqual(delivered.delivered_at, replay.delivered_at)


class ShopSubscriptionTests(TestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="订阅商城")
        user = TelegramUser.objects.create(telegram_id=201)
        self.owner = ShopOwner(self.bot.pk, 123, user.telegram_id)
        self.product = ShopProduct.objects.create(
            bot=self.bot, name="会员", currency="USDT", price_sun=10, stock=5, subscription_days=30,
        )
        credit_balance(self.owner, currency="USDT", amount_sun=50, reference="purchase-credit")
        self.request = {
            "product_id": self.product.pk, "quantity": 1, "expected_product_name": self.product.name,
            "expected_currency": "USDT", "expected_price_sun": 10, "expected_subscription_days": 30,
        }

    def purchase(self, **changes):
        return place_order(self.owner, **{**self.request, "request_id": uuid4(), **changes})

    def assert_purchased_units(self, units):
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 5 - units)
        self.assertEqual(shop_summary(self.owner).usdt_balance_sun, 50 - 10 * units)
        self.assertEqual(
            sum(ShopLedgerEntry.objects.filter(kind="order").values_list("amount_sun", flat=True)), -10 * units,
        )

    def test_multiple_units_and_early_renewal_keep_each_orders_window_after_replay(self):
        start = datetime(2028, 2, 28, 22, 22, tzinfo=UTC)
        with patch("botcore.commerce.services.timezone.now", return_value=start):
            first = self.purchase(quantity=2)
        end = start + timedelta(days=60)
        self.assertEqual(first.status, ShopOrder.Status.DELIVERED)
        self.assertEqual((first.created_at, first.delivered_at), (start, start))
        self.assertEqual((first.subscription_starts_at, first.subscription_expires_at), (start, end))
        self.assertEqual(first.subscription_days, 30)

        ShopProduct.objects.filter(pk=self.product.pk).update(subscription_days=7)
        with patch("botcore.commerce.services.timezone.now", return_value=end - timedelta(minutes=1)):
            renewed = self.purchase(expected_subscription_days=7)
        new_end = end + timedelta(days=7)
        self.assertEqual(renewed.subscription_days, 7)
        self.assertEqual((renewed.subscription_starts_at, renewed.subscription_expires_at), (end, new_end))
        self.assertEqual(renewed.delivered_at, end - timedelta(minutes=1))

        ShopProduct.objects.filter(pk=self.product.pk).update(enabled=False)
        replay = self.purchase(request_id=first.request_id, quantity=2)
        self.assertEqual(replay.pk, first.pk)
        self.assertEqual((replay.subscription_starts_at, replay.subscription_expires_at), (start, end))
        with self.assertRaisesRegex(ShopError, "已用于其他"):
            self.purchase(request_id=first.request_id, quantity=2, expected_subscription_days=7)
        delivered = mark_order_delivered(bot_id=self.bot.pk, public_id=renewed.public_id)
        self.assertEqual(delivered.delivered_at, renewed.delivered_at)
        with self.assertNumQueries(1):
            current = list_subscriptions(self.owner).get()
            self.assertEqual((current.starts_at, current.expires_at, current.latest_order), (start, new_end, renewed))
            self.assertFalse(current.product.enabled)
        self.assertEqual(ShopOrder.objects.count(), 2)
        self.assert_purchased_units(3)

    def test_at_or_after_expiry_restarts_the_term_and_keeps_other_accounts_separate(self):
        first = self.purchase()
        expiry = first.subscription_expires_at
        for delay in (timedelta(), timedelta(hours=1)):
            start = expiry + delay
            with patch("botcore.commerce.services.timezone.now", return_value=start):
                renewal = self.purchase()
            expiry = start + timedelta(days=30)
            self.assertEqual((renewal.subscription_starts_at, renewal.subscription_expires_at), (start, expiry))
            current = ShopSubscription.objects.get()
            self.assertEqual((current.starts_at, current.expires_at), (start, expiry))
        for other in (
            ShopOwner(self.bot.pk, 123, 202),
            ShopOwner(self.bot.pk, 124, self.owner.telegram_user_id),
            ShopOwner(self.bot.pk + 1, 123, self.owner.telegram_user_id),
        ):
            self.assertFalse(list_subscriptions(other).exists())
        self.assert_purchased_units(3)

    def test_legacy_stale_and_invalid_quote_terms_cannot_charge(self):
        legacy = self.request.copy()
        del legacy["expected_subscription_days"]
        with self.assertRaisesRegex(ShopError, "天数已更新"):
            place_order(self.owner, request_id=uuid4(), **legacy)
        for days in (7, -1, MAX_SUBSCRIPTION_DAYS + 1, True, None, "30", 30.0):
            with self.subTest(days=days), self.assertRaises(ShopError):
                self.purchase(expected_subscription_days=days)
        self.assertFalse(ShopOrder.objects.exists())
        self.assertFalse(ShopSubscription.objects.exists())
        self.assert_purchased_units(0)

    def test_overflow_rejected_before_charging_including_local_date_conversion(self):
        ShopProduct.objects.filter(pk=self.product.pk).update(stock=None)
        credit_balance(self.owner, currency="USDT", amount_sun=10 * MAX_QUANTITY, reference="large-credit")
        balance = shop_summary(self.owner).usdt_balance_sun
        with self.assertRaisesRegex(ShopError, "到期时间"):
            self.purchase(quantity=MAX_QUANTITY)
        # 该笔在 UTC 下仍是 9999 年，转换为北京时间就会超出可表示的年份。
        start = datetime(9999, 12, 1, 16, 0, tzinfo=UTC)
        with patch("botcore.commerce.services.timezone.now", return_value=start):
            with self.assertRaisesRegex(ShopError, "到期时间"):
                self.purchase()
        self.assertEqual(shop_summary(self.owner).usdt_balance_sun, balance)
        self.assertFalse(ShopOrder.objects.exists())
        self.assertFalse(ShopSubscription.objects.exists())

    def test_subscription_or_ledger_failure_rolls_back_and_same_request_can_retry(self):
        first_request = uuid4()
        with patch.object(ShopSubscription, "save", side_effect=RuntimeError("订阅保存失败")):
            with self.assertRaisesRegex(RuntimeError, "订阅保存失败"):
                self.purchase(request_id=first_request)
        self.assert_purchased_units(0)
        self.assertFalse(ShopOrder.objects.exists())
        self.assertFalse(ShopSubscription.objects.exists())
        first = self.purchase(request_id=first_request)
        retry = uuid4()
        with patch.object(ShopLedgerEntry.objects, "create", side_effect=RuntimeError("流水保存失败")):
            with self.assertRaisesRegex(RuntimeError, "流水保存失败"):
                self.purchase(request_id=retry)
        self.assert_purchased_units(1)
        self.assertEqual(ShopOrder.objects.count(), 1)
        current = ShopSubscription.objects.get()
        self.assertEqual((current.latest_order, current.expires_at), (first, first.subscription_expires_at))
        renewed = self.purchase(request_id=retry)
        self.assertEqual(renewed.subscription_starts_at, first.subscription_expires_at)
        self.assert_purchased_units(2)

    def test_database_guards_against_invalid_intervals_and_missing_delivery(self):
        order = self.purchase()
        for fields in (
            {"subscription_starts_at": None}, {"subscription_expires_at": order.subscription_starts_at},
            {"subscription_days": 0}, {"subscription_days": MAX_SUBSCRIPTION_DAYS + 1},
            {"status": ShopOrder.Status.PAID, "delivered_at": None},
        ):
            with self.subTest(fields=fields), self.assertRaises(IntegrityError), transaction.atomic():
                ShopOrder.objects.filter(pk=order.pk).update(**fields)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ShopSubscription.objects.update(expires_at=order.subscription_starts_at)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ShopProduct.objects.update(subscription_days=MAX_SUBSCRIPTION_DAYS + 1)


class CommerceConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="并发商城")
        self.owners = [ShopOwner(self.bot.pk, 128, user_id) for user_id in (111, 222)]
        for owner in self.owners:
            TelegramUser.objects.create(telegram_id=owner.telegram_user_id)

    def run_concurrently(self, operation):
        ready = Barrier(2, timeout=10)

        def attempt_operation(owner):
            try:
                ready.wait()
                for attempt in range(10):
                    try:
                        return operation(owner)
                    except ShopError as exc:
                        return exc.code
                    except OperationalError as exc:
                        # SQLite 内存测试库竞争时允许调用端按原确认标识重试。
                        if "locked" not in str(exc) or attempt == 9:
                            raise
                        time.sleep(0.02)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(attempt_operation, self.owners))

    def test_two_owners_do_not_oversell_final_unit(self):
        product = ShopProduct.objects.create(bot=self.bot, name="限量商品", currency="TRX", price_sun=1, stock=1)
        for owner in self.owners:
            credit_balance(owner, currency="TRX", amount_sun=1, reference=f"credit-{owner.telegram_user_id}")
        requests = {owner: uuid4() for owner in self.owners}

        def purchase(owner):
            return place_order(
                owner, product_id=product.pk, quantity=1, expected_product_name=product.name, expected_currency="TRX",
                expected_price_sun=1, request_id=requests[owner],
            ).status

        self.assertCountEqual(self.run_concurrently(purchase), ["paid", "insufficient_stock"])
        product.refresh_from_db()
        self.assertEqual(product.stock, 0)
        self.assertEqual(ShopOrder.objects.count(), 1)
        self.assertEqual(ShopLedgerEntry.objects.filter(kind=ShopLedgerEntry.Kind.ORDER).count(), 1)
        self.assertEqual(sum(shop_summary(owner).trx_balance_sun for owner in self.owners), 1)

    def test_two_owners_cannot_credit_the_same_external_reference(self):
        def recharge(owner):
            entry = credit_balance(owner, currency="TRX", amount_sun=1, reference="same-confirmed-transfer")
            return entry.kind

        self.assertCountEqual(self.run_concurrently(recharge), ["recharge", "credit_conflict"])
        self.assertEqual(ShopLedgerEntry.objects.count(), 1)
        self.assertEqual(ShopAccount.objects.count(), 1)
        self.assertEqual(sum(shop_summary(owner).trx_balance_sun for owner in self.owners), 1)

    def test_same_account_concurrent_first_purchase_replay_and_two_renewals(self):
        buyer = self.owners[0]
        product = ShopProduct.objects.create(
            bot=self.bot, name="周卡", currency="TRX", price_sun=1, stock=3, subscription_days=7,
        )
        credit_balance(buyer, currency="TRX", amount_sun=3, reference="subscription-credit")
        first_id = uuid4()
        requests = dict.fromkeys(self.owners, first_id)

        def purchase(worker):
            return place_order(
                buyer, product_id=product.pk, quantity=1, expected_product_name=product.name, expected_currency="TRX",
                expected_price_sun=1, expected_subscription_days=7, request_id=requests[worker],
            ).pk

        original_ids = self.run_concurrently(purchase)
        first = ShopOrder.objects.get()
        self.assertEqual(original_ids, [first.pk, first.pk])
        self.assertEqual(shop_summary(buyer).trx_balance_sun, 2)
        requests = {worker: uuid4() for worker in self.owners}
        renewals = self.run_concurrently(purchase)
        self.assertEqual(len(set(renewals)), 2)
        second, third = ShopOrder.objects.filter(pk__in=renewals).order_by("pk")
        self.assertEqual(second.subscription_starts_at, first.subscription_expires_at)
        self.assertEqual(third.subscription_starts_at, second.subscription_expires_at)
        current = ShopSubscription.objects.get()
        self.assertEqual(current.latest_order, third)
        self.assertEqual(current.expires_at - current.starts_at, timedelta(days=21))
        self.assertEqual(shop_summary(buyer).trx_balance_sun, 0)
        self.assertEqual(ShopLedgerEntry.objects.filter(kind="order").count(), 3)
        product.refresh_from_db()
        self.assertEqual(product.stock, 0)

    def test_concurrent_delivery_keeps_one_timestamp_and_one_debit(self):
        owner = self.owners[0]
        product = ShopProduct.objects.create(bot=self.bot, name="交付商品", currency="TRX", price_sun=1)
        credit_balance(owner, currency="TRX", amount_sun=2, reference="delivery-credit")
        order = place_order(
            owner, product_id=product.pk, quantity=1, expected_product_name=product.name,
            expected_currency="TRX", expected_price_sun=1, request_id=uuid4(),
        )
        results = self.run_concurrently(
            lambda _: mark_order_delivered(bot_id=self.bot.pk, public_id=order.public_id).delivered_at,
        )
        order.refresh_from_db()
        self.assertIsNotNone(order.delivered_at)
        self.assertEqual(results, [order.delivered_at, order.delivered_at])
        self.assertEqual(shop_summary(owner).trx_balance_sun, 1)
        self.assertEqual(ShopLedgerEntry.objects.filter(order=order).count(), 1)
