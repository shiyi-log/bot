import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.db import OperationalError, connections
from django.test import TestCase, TransactionTestCase

from botcore.commerce.models import ShopAccount, ShopLedgerEntry, ShopOrder, ShopProduct
from botcore.commerce.services import (
    MAX_AMOUNT_SUN,
    ShopError,
    ShopOwner,
    credit_balance,
    format_sun,
    get_order,
    list_orders,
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
