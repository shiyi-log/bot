"""验证人工处理字段与原有订单、旧进程写入和降级的兼容性。"""

from datetime import timedelta
from uuid import uuid4

from django.db import IntegrityError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone


class OrderHandlingMigrationTests(TransactionTestCase):
    previous = [("botcore", "0043_price_888_button_presets")]
    current = [("botcore", "0044_order_handling")]

    @staticmethod
    def restore_schema():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def setUp(self):
        self.addCleanup(self.restore_schema)
        old = MigrationExecutor(connection).migrate(self.previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="测试商城", telegram_id=200)
        user = old.get_model("botcore", "TelegramUser").objects.create(telegram_id=201)
        account = old.get_model("botcore", "ShopAccount").objects.create(
            bot=bot, telegram_bot_id=bot.telegram_id, user=user, trx_balance_sun=1000,
        )
        product = old.get_model("botcore", "ShopProduct").objects.create(
            bot=bot, name="测试商品", currency="TRX", price_sun=500,
        )
        self.orders = old.get_model("botcore", "ShopOrder").objects
        self.recharges = old.get_model("botcore", "ShopRechargeRequest").objects
        self.order = dict(
            account_id=account.pk, product_id=product.pk, product_name=product.name, quantity=1,
            currency=product.currency, unit_price_sun=product.price_sun, total_sun=product.price_sun,
        )
        self.recharge = dict(account_id=account.pk, receiving_address="T" + "A" * 33)
        self.orders.create(**self.order, request_id=uuid4(), status="delivered", delivered_at=timezone.now())
        self.recharges.create(**self.recharge, tx_id="ab" * 32)

    def test_existing_orders_and_legacy_writes_round_trip_without_changing_transaction_fields(self):
        before = (list(self.orders.values()), list(self.recharges.values()))
        new = MigrationExecutor(connection).migrate(self.current).apps
        self.assertEqual((list(self.orders.values()), list(self.recharges.values())), before)
        # 模拟未重启的旧进程，写入时不会为新字段提供值。
        self.orders.create(**self.order, request_id=uuid4())
        self.recharges.create(
            **self.recharge, currency="TRX", requested_amount_sun=1000, expected_amount_sun=1100,
            expires_at=timezone.now() + timedelta(minutes=30),
        )
        after = (list(self.orders.values()), list(self.recharges.values()))
        for name in ("ShopOrder", "ShopRechargeRequest"):
            rows = new.get_model("botcore", name).objects
            self.assertEqual(list(rows.values_list("handling_status", "handling_version")), [("unhandled", 0)] * 2)
            with self.assertRaises(IntegrityError), transaction.atomic():
                rows.update(handling_status="invalid")

        self.assertEqual(MigrationExecutor(connection).migration_plan(self.current), [])
        for target in (self.previous, self.current):
            MigrationExecutor(connection).migrate(target)
            self.assertEqual((list(self.orders.values()), list(self.recharges.values())), after)

    def test_rollback_protects_each_status_and_version_before_any_schema_change(self):
        new = MigrationExecutor(connection).migrate(self.current).apps
        for name in ("ShopOrder", "ShopRechargeRequest"):
            rows = new.get_model("botcore", name).objects
            for status, version in (("processing", 1), ("unhandled", 2)):
                with self.subTest(name=name, status=status):
                    rows.update(handling_status=status, handling_version=version)
                    with CaptureQueriesContext(connection) as queries, self.assertRaisesRegex(
                        IrreversibleError, "人工处理",
                    ):
                        MigrationExecutor(connection).migrate(self.previous)
                    for query in queries:
                        self.assertNotRegex(query["sql"], r"(?i)^\s*(ALTER|DROP|CREATE|RENAME)\b")
                    self.assertEqual(rows.values_list("handling_status", "handling_version").get(), (status, version))
            rows.update(handling_status="unhandled", handling_version=0)
