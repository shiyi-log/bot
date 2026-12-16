"""验证商城订阅升级兼容普通交易，回退前保护套餐、时段和商品请求号。"""

from datetime import timedelta
from uuid import uuid4

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone


class ShopSubscriptionMigrationTests(TransactionTestCase):
    previous = [("botcore", "0045_button_presets")]
    current = [("botcore", "0046_shop_subscriptions")]

    @staticmethod
    def restore_schema():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def setUp(self):
        self.addCleanup(self.restore_schema)
        old = MigrationExecutor(connection).migrate(self.previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="旧商城", telegram_id=501)
        user = old.get_model("botcore", "TelegramUser").objects.create(telegram_id=502)
        self.button = old.get_model("botcore", "TelegramBotButton").objects.create(bot=bot, module="shop", text="商城")
        self.account = old.get_model("botcore", "ShopAccount").objects.create(
            bot=bot, telegram_bot_id=bot.telegram_id, user=user, usdt_balance_sun=8_000_000,
        )
        self.legacy = {
            name: old.get_model("botcore", name).objects
            for name in ("ShopAccount", "ShopProduct", "ShopQuote", "ShopOrder", "ShopLedgerEntry")
        }
        self.create_legacy_purchase("原有商品")

    def create_legacy_purchase(self, name):
        product = self.legacy["ShopProduct"].create(
            bot_id=self.account.bot_id, name=name, currency="USDT", price_sun=1_000_000, stock=3,
        )
        quote = self.legacy["ShopQuote"].create(
            button=self.button, telegram_bot_id=self.account.telegram_bot_id, user_id=self.account.user_id,
            product=product, product_name=name, currency=product.currency, price_sun=product.price_sun,
            quantity=1, expires_at=timezone.now() + timedelta(minutes=10),
        )
        order = self.legacy["ShopOrder"].create(
            account=self.account, request_id=quote.pk, product=product, product_name=name, quantity=quote.quantity,
            currency=quote.currency, unit_price_sun=quote.price_sun, total_sun=quote.price_sun,
            status="delivered", delivered_at=timezone.now(), handling_status="handled", handling_version=1,
        )
        self.legacy["ShopLedgerEntry"].create(
            account=self.account, order=order, kind="order", currency=order.currency,
            amount_sun=-order.total_sun, reference=str(order.public_id),
        )

    def legacy_snapshot(self):
        return {name: list(rows.order_by("pk").values()) for name, rows in self.legacy.items()}

    def test_ordinary_sales_and_legacy_writes_survive_upgrade_rollback_and_reapply(self):
        before = self.legacy_snapshot()
        MigrationExecutor(connection).migrate(self.current)
        self.assertEqual(self.legacy_snapshot(), before)
        self.assertEqual(MigrationExecutor(connection).migration_plan(self.current), [])
        # 模拟旧进程仍按 0045 写入，数据库默认值应当与旧记录升级结果一致。
        self.create_legacy_purchase("升级后普通商品")
        after = self.legacy_snapshot()
        for target in (self.current, self.previous, self.current):
            new = MigrationExecutor(connection).migrate(target).apps
            self.assertEqual(self.legacy_snapshot(), after)
            if target == self.current:
                self.assertFalse(new.get_model("botcore", "ShopSubscription").objects.exists())
                for name, defaults in (
                    ("ShopProduct", {"create_request_id": None, "create_request_digest": ""}),
                    ("ShopQuote", {}),
                    ("ShopOrder", {"subscription_starts_at": None, "subscription_expires_at": None}),
                ):
                    rows = new.get_model("botcore", name).objects.order_by("pk")
                    self.assertEqual(list(rows.values()), [
                        dict(row, subscription_days=0, **defaults) for row in after[name]
                    ])

    def assert_rollback_blocked(self, rows):
        before = list(rows.values())
        # MySQL 的表结构变更不能随事务回滚，须在第一条 DDL 前拒绝回退。
        with CaptureQueriesContext(connection) as queries, self.assertRaises(IrreversibleError):
            MigrationExecutor(connection).migrate(self.previous)
        for query in queries:
            self.assertNotRegex(query["sql"], r"(?i)^\s*(ALTER|DROP|CREATE|RENAME)\b")
        self.assertEqual(MigrationExecutor(connection).migration_plan(self.current), [])
        self.assertEqual(list(rows.values()), before)

    def test_each_subscription_record_and_creation_request_independently_blocks_rollback(self):
        new = MigrationExecutor(connection).migrate(self.current).apps
        order = new.get_model("botcore", "ShopOrder").objects.get()
        start = order.delivered_at
        end = start + timedelta(days=30)
        for name, fields in (
            ("ShopProduct", {"create_request_id": uuid4()}),
            ("ShopProduct", {"create_request_digest": "ab" * 32}),
            ("ShopProduct", {"subscription_days": 30}),
            ("ShopQuote", {"subscription_days": 30}),
            ("ShopOrder", {"subscription_days": 30, "subscription_starts_at": start, "subscription_expires_at": end}),
        ):
            with self.subTest(model=name, fields=fields):
                rows = new.get_model("botcore", name).objects
                original = rows.values(*fields).get()
                rows.update(**fields)
                self.assert_rollback_blocked(rows)
                rows.update(**original)

        # 单独保留订阅记录，验证即使历史订单快照缺失也不能删除该表。
        subscriptions = new.get_model("botcore", "ShopSubscription").objects
        subscriptions.create(
            account_id=order.account_id, product_id=order.product_id, latest_order=order, starts_at=start, expires_at=end,
        )
        self.assert_rollback_blocked(subscriptions)
