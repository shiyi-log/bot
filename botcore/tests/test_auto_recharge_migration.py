from datetime import timedelta

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone


class AutomaticRechargeMigrationTests(TransactionTestCase):
    previous = [("botcore", "0033_usdt_price_button")]
    target = [("botcore", "0034_automatic_recharge")]

    @staticmethod
    def restore_schema():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def setUp(self):
        self.addCleanup(self.restore_schema)
        apps = MigrationExecutor(connection).migrate(self.previous).apps
        bot = apps.get_model("botcore", "TelegramBot").objects.create(name="充值测试", telegram_id=91)
        user = apps.get_model("botcore", "TelegramUser").objects.create(telegram_id=92)
        self.account = apps.get_model("botcore", "ShopAccount").objects.create(
            bot=bot, telegram_bot_id=bot.telegram_id, user=user, trx_balance_sun=1_000_000,
        )
        self.draft = apps.get_model("botcore", "ShopRechargeDraft").objects.create(
            bot=bot, telegram_bot_id=bot.telegram_id, telegram_user_id=user.telegram_id,
            button_id=3, module="recharge", receiving_address="T" + "A" * 33,
            expires_at=timezone.now() + timedelta(minutes=10),
        )
        self.legacy = apps.get_model("botcore", "ShopRechargeRequest").objects
        self.entries = apps.get_model("botcore", "ShopLedgerEntry").objects
        self.reviewer = apps.get_model("auth", "User").objects.create(username="reviewer")

    def test_legacy_claims_receive_stable_numbers_without_changing_ledger_or_draft(self):
        base = {"account": self.account, "receiving_address": self.draft.receiving_address}
        reviewed = {"reviewed_by": self.reviewer, "reviewed_at": timezone.now()}
        self.legacy.create(**base, tx_id="ab" * 32)
        self.legacy.create(**base, **reviewed, tx_id="cd" * 32, status="rejected")
        credit = self.legacy.create(
            **base, **reviewed, tx_id="ef" * 32, status="credited",
            redis_event_index=0, currency="TRX", amount_sun=1_000_000,
        )
        self.entries.create(
            account=self.account, kind="recharge", reference=f"tron:{credit.tx_id}:0",
            currency=credit.currency, amount_sun=credit.amount_sun,
        )
        original = list(self.legacy.values())
        ledger = list(self.entries.values())
        numbers = {row["id"]: f"RCL{row['id']}" for row in original}

        for target in (self.target, self.target, self.previous, self.target):
            apps = MigrationExecutor(connection).migrate(target).apps
            self.assertEqual(list(self.legacy.values()), original)
            self.assertEqual(list(self.entries.values()), ledger)
            self.account.refresh_from_db()
            self.assertEqual(self.account.trx_balance_sun, credit.amount_sun)
            draft = apps.get_model("botcore", "ShopRechargeDraft").objects.get(pk=self.draft.pk)
            self.assertEqual(draft.receiving_address, self.draft.receiving_address)
            if target == self.target:
                orders = apps.get_model("botcore", "ShopRechargeRequest").objects
                self.assertEqual(dict(orders.values_list("pk", "order_number")), numbers)
                self.assertFalse(orders.filter(expected_amount_sun__isnull=False).exists())
                self.assertFalse(apps.get_model("botcore", "ShopRechargeNotification").objects.exists())
                self.assertEqual(draft.currency, "")

    def assert_rollback_blocked(self):
        # MySQL 无法回滚表结构变更，必须在逆向迁移执行任何 DDL 之前拦截。
        with CaptureQueriesContext(connection) as queries, self.assertRaises(IrreversibleError):
            MigrationExecutor(connection).migrate(self.previous)
        for query in queries:
            self.assertNotRegex(query["sql"], r"(?i)^\s*(ALTER|DROP|CREATE|RENAME)\b")
        self.assertIn(self.target[0], MigrationRecorder(connection).applied_migrations())

    def test_each_new_input_or_order_independently_blocks_rollback_before_schema_changes(self):
        apps = MigrationExecutor(connection).migrate(self.target).apps
        drafts = apps.get_model("botcore", "ShopRechargeDraft").objects
        drafts.filter(pk=self.draft.pk).update(currency="USDT")
        self.assert_rollback_blocked()
        self.assertEqual(drafts.get(pk=self.draft.pk).currency, "USDT")

        drafts.filter(pk=self.draft.pk).delete()
        order = apps.get_model("botcore", "ShopRechargeRequest").objects.create(
            account_id=self.account.pk, currency="USDT", receiving_address=self.draft.receiving_address,
            requested_amount_sun=1_000_000, expected_amount_sun=1_000_100,
            expires_at=timezone.now() + timedelta(minutes=30),
        )
        self.assert_rollback_blocked()
        order.refresh_from_db()
        self.assertEqual(order.expected_amount_sun, 1_000_100)
