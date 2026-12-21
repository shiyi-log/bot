"""从已有商城钱包和充值流水升级，并验证有调账时回退必须保留原表。"""

from uuid import uuid4

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext


class BalanceAdjustmentMigrationTests(TransactionTestCase):
    previous = [("botcore", "0058_shop_cdks")]
    current = [("botcore", "0059_shop_balance_adjustments")]

    @staticmethod
    def restore_schema():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_existing_credits_round_trip_and_new_adjustments_block_downgrade_before_ddl(self):
        self.addCleanup(self.restore_schema)
        old = MigrationExecutor(connection).migrate(self.previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="旧库", telegram_id=100)
        user = old.get_model("botcore", "TelegramUser").objects.create(telegram_id=101)
        account = old.get_model("botcore", "ShopAccount").objects.create(
            bot=bot, telegram_bot_id=100, user=user, trx_balance_sun=50,
        )
        entries = old.get_model("botcore", "ShopLedgerEntry").objects
        entries.create(account=account, amount_sun=50, reference="legacy-credit", currency="TRX", kind="recharge")
        before = list(entries.values())
        for target in (self.current, self.previous, self.current):
            apps = MigrationExecutor(connection).migrate(target).apps
            self.assertEqual(list(entries.values()), before)
            account.refresh_from_db()
            self.assertEqual(account.trx_balance_sun, 50)

        orders = apps.get_model("botcore", "ShopBalanceAdjustment").objects
        public_id = uuid4()
        debit = apps.get_model("botcore", "ShopLedgerEntry").objects.create(
            account_id=account.pk, amount_sun=-1, reference=str(public_id), currency="TRX", kind="adjust",
        )
        orders.create(
            ledger=debit, request_id=uuid4(), public_id=public_id, balance_version="1" * 64,
            operator_name="former-admin", reason="测试调整", balance_before_sun=50, balance_after_sun=49,
        )
        account.trx_balance_sun = 49
        account.save(update_fields=["trx_balance_sun"])
        with CaptureQueriesContext(connection) as queries, self.assertRaisesRegex(IrreversibleError, "余额调整"):
            MigrationExecutor(connection).migrate(self.previous)
        for query in queries:
            self.assertNotRegex(query["sql"], r"(?i)^\s*(ALTER|DROP|CREATE|RENAME)\b")
        self.assertEqual(orders.get().public_id, public_id)
        self.assertEqual(entries.get(pk=debit.pk).amount_sun, -1)
