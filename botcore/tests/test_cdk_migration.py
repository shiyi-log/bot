"""验证 0058 兼容既有商城数据，并在删除 CDK 记录前拒绝回退。"""

from uuid import uuid4

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext


class ShopCdkMigrationTests(TransactionTestCase):
    previous = [("botcore", "0057_single_recipient")]
    current = [("botcore", "0058_shop_cdks")]

    @staticmethod
    def restore_latest():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def setUp(self):
        self.addCleanup(self.restore_latest)
        old = MigrationExecutor(connection).migrate(self.previous).apps
        self.bot = old.get_model("botcore", "TelegramBot").objects.create(name="旧商城", telegram_id=501)
        user = old.get_model("botcore", "TelegramUser").objects.create(telegram_id=502)
        self.legacy = {
            name: old.get_model("botcore", name).objects
            for name in ("ShopAccount", "ShopProduct", "ShopOrder", "ShopLedgerEntry")
        }
        self.account = self.legacy["ShopAccount"].create(
            bot=self.bot, telegram_bot_id=self.bot.telegram_id, user=user,
            trx_balance_sun=1_000_001, usdt_balance_sun=9_007_199_254_740_993,
        )
        self.create_legacy_purchase(row=1)

    def create_legacy_purchase(self, row):
        product = self.legacy["ShopProduct"].create(
            bot=self.bot, name=f"商品 {row}", currency="USDT", price_sun=1_000_001,
            stock=3, row=row, position=2, create_request_id=uuid4(), create_request_digest="ab" * 32,
        )
        order = self.legacy["ShopOrder"].create(
            account=self.account, request_id=uuid4(), product=product, product_name=product.name,
            quantity=1, currency=product.currency, unit_price_sun=product.price_sun, total_sun=product.price_sun,
            handling_status="handled", handling_version=1,
        )
        self.legacy["ShopLedgerEntry"].create(
            account=self.account, order=order, kind="order", currency=order.currency,
            amount_sun=-order.total_sun, reference=str(order.public_id),
        )

    def snapshot(self):
        return {name: list(rows.order_by("pk").values()) for name, rows in self.legacy.items()}

    def test_upgrade_old_writer_rollback_and_reapply_preserve_purchases_and_balances(self):
        before = self.snapshot()
        MigrationExecutor(connection).migrate(self.current)
        self.assertEqual(self.snapshot(), before)
        # 旧进程仍按 0057 写入时，也要由数据库提供与既有商品和订单相同的默认值。
        self.create_legacy_purchase(row=2)
        after = self.snapshot()
        for target in (self.current, self.previous, self.current):
            new = MigrationExecutor(connection).migrate(target).apps
            self.assertEqual(self.snapshot(), after)
            self.assertEqual(MigrationExecutor(connection).migration_plan(target), [])
            if target == self.current:
                for name, defaults in (
                    ("ShopProduct", {"cdk_enabled": False}),
                    ("ShopOrder", {"payment_channel": "balance"}),
                ):
                    rows = new.get_model("botcore", name).objects.order_by("pk")
                    self.assertEqual(list(rows.values()), [dict(row, **defaults) for row in after[name]])
                for name in ("ShopCdkBatch", "ShopCdkCode", "ShopCdkRedemption", "ShopCdkSettings"):
                    self.assertFalse(new.get_model("botcore", name).objects.exists())

    def assert_rollback_blocked(self, *tables):
        before = [list(rows.values()) for rows in tables]
        # MySQL 的 DDL 不能随事务回滚，必须在执行任何表结构变更前停止。
        with CaptureQueriesContext(connection) as queries, self.assertRaises(IrreversibleError):
            MigrationExecutor(connection).migrate(self.previous)
        for query in queries:
            self.assertNotRegex(query["sql"], r"(?i)^\s*(ALTER|DROP|CREATE|RENAME)\b")
        self.assertEqual(MigrationExecutor(connection).migration_plan(self.current), [])
        self.assertEqual([list(rows.values()) for rows in tables], before)

    def test_active_switches_orders_and_issued_codes_each_prevent_destructive_rollback(self):
        new = MigrationExecutor(connection).migrate(self.current).apps
        products = new.get_model("botcore", "ShopProduct").objects
        orders = new.get_model("botcore", "ShopOrder").objects
        settings = new.get_model("botcore", "ShopCdkSettings").objects
        batches = new.get_model("botcore", "ShopCdkBatch").objects
        codes = new.get_model("botcore", "ShopCdkCode").objects
        redemptions = new.get_model("botcore", "ShopCdkRedemption").objects
        products.update(cdk_enabled=True)
        self.assert_rollback_blocked(products)
        products.update(cdk_enabled=False)
        orders.update(payment_channel="cdk")
        self.assert_rollback_blocked(orders)
        orders.update(payment_channel="balance")
        identity = {"bot_id": self.bot.pk, "telegram_bot_id": self.bot.telegram_id}
        settings.create(**identity, recharge_enabled=True)
        self.assert_rollback_blocked(settings)
        settings.all().delete()
        batch = batches.create(**identity, kind="product", product=products.get(), request_id=uuid4(), count=1)
        code = codes.create(batch=batch, code_digest="ab" * 32, code_suffix="ABCDEF")
        self.assert_rollback_blocked(batches, codes)
        product = products.get()
        order = orders.create(
            account_id=self.account.pk, request_id=uuid4(), product=product, product_name=product.name,
            quantity=1, currency=product.currency, unit_price_sun=product.price_sun, total_sun=product.price_sun,
            payment_channel="cdk",
        )
        redemptions.create(account_id=self.account.pk, code=code, product_order=order)
        self.assert_rollback_blocked(batches, codes, redemptions, orders)
