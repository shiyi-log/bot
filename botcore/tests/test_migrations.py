from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from botcore.models import TelegramBot, TronAddress, TronAlert


class DatabaseTextComparisonTests(TestCase):
    def test_address_identity_and_keyboard_labels_preserve_case(self):
        first = TronAddress.objects.create(address="SyntheticAddress")
        second = TronAddress.objects.create(address="syntheticaddress")
        self.assertEqual(TronAddress.objects.get(address=first.address), first)
        self.assertEqual(TronAddress.objects.get(address=second.address), second)
        self.assertCountEqual(TronAddress.objects.filter(address__icontains="ADDRESS"), [first, second])

        bot = TelegramBot.objects.create(name="测试机器人")
        bot.buttons.create(placement="keyboard", text="Help", position=1)
        bot.buttons.create(placement="keyboard", text="help", position=2)
        bot.buttons.create(placement="keyboard", text="Help", position=3, enabled=False)
        bot.buttons.create(placement="inline", text="Help", position=1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            bot.buttons.create(placement="keyboard", text="Help", position=4)

    def test_chain_alert_identity_allows_multiple_resource_snapshots(self):
        address = TronAddress.objects.create(address="SyntheticAddress")
        for _ in range(2):
            TronAlert.objects.create(address=address, alert_type=TronAlert.Type.RESOURCE_CHANGED)
        chain_alert = {"address": address, "alert_type": TronAlert.Type.PERMISSION_CHANGED, "tx_id": "testTx"}
        TronAlert.objects.create(**chain_alert)
        with self.assertRaises(IntegrityError), transaction.atomic():
            TronAlert.objects.create(**chain_alert)
        TronAlert.objects.create(**chain_alert, event_index=1)


class TelegramLoginAccountPhoneMigrationTests(TransactionTestCase):
    migrate_from = [
        ("botcore", "0008_telegramloginaccount_botsettings_telegram_api_hash_and_more"),
    ]
    migrate_to = [
        ("botcore", "0009_secure_telegram_login_account_phone"),
    ]

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old_apps = executor.loader.project_state(self.migrate_from).apps
        account_model = old_apps.get_model("botcore", "TelegramLoginAccount")
        now = timezone.now()

        donor = account_model.objects.create(
            label="Newest donor",
            phone="+1 (202) 555-0100",
            username="merged_username",
            status="pending",
        )
        winner = account_model.objects.create(
            label="Session winner",
            phone="+12025550100",
            username="",
            status="logged_in",
            session_string="fernet:fake-existing-session",
        )
        account_model.objects.create(
            label="International prefix duplicate",
            phone="0012025550100",
            first_name="Prefix",
            status="pending",
        )
        account_model.objects.filter(pk=donor.pk).update(updated_at=now)
        account_model.objects.filter(pk=winner.pk).update(updated_at=now - timedelta(days=1))
        account_model.objects.create(label="Blank", phone="")
        account_model.objects.create(label="Whitespace", phone="   ")
        self.winner_id = winner.pk

        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_to)
        self.apps = executor.loader.project_state(self.migrate_to).apps

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_cleanup_keeps_best_account_merges_public_identity_and_adds_constraints(self):
        account_model = self.apps.get_model("botcore", "TelegramLoginAccount")
        accounts = list(account_model.objects.all())

        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0].pk, self.winner_id)
        self.assertEqual(accounts[0].phone, "+12025550100")
        self.assertEqual(accounts[0].username, "merged_username")
        self.assertEqual(accounts[0].first_name, "Prefix")
        self.assertEqual(accounts[0].status, "logged_in")
        self.assertTrue(accounts[0].session_string)

        with self.assertRaises(IntegrityError), transaction.atomic():
            account_model.objects.create(label="Duplicate", phone="+12025550100")
        with self.assertRaises(IntegrityError), transaction.atomic():
            account_model.objects.create(label="Blank", phone="")


class TelegramUpdateReceiptMigrationTests(TransactionTestCase):
    def test_existing_counts_survive_receipt_schema_upgrade_and_rollback(self):
        previous = [("botcore", "0013_telegrambot_managed_token")]
        target = [("botcore", "0014_telegram_update_receipt")]
        executor = MigrationExecutor(connection)
        self.addCleanup(self.restore_latest_schema)
        executor.migrate(previous)
        old_apps = executor.loader.project_state(previous).apps
        user_model = old_apps.get_model("botcore", "TelegramUser")
        bot_model = old_apps.get_model("botcore", "TelegramBot")
        bot_user_model = old_apps.get_model("botcore", "TelegramBotUser")
        bot = bot_model.objects.create(name="Existing bot")
        user = user_model.objects.create(telegram_id=42, message_count=8)
        bot_user_model.objects.create(bot=bot, user=user, message_count=7)

        executor = MigrationExecutor(connection)
        executor.migrate(target)
        new_apps = executor.loader.project_state(target).apps
        receipt_model = new_apps.get_model("botcore", "TelegramUpdateReceipt")
        self.assertFalse(receipt_model.objects.exists())
        receipt_model.objects.create(bot_id=bot.pk, telegram_bot_id=19, update_id=51)
        with self.assertRaises(IntegrityError), transaction.atomic():
            receipt_model.objects.create(bot_id=bot.pk, telegram_bot_id=19, update_id=51)
        self.assertEqual(new_apps.get_model("botcore", "TelegramUser").objects.get(pk=user.pk).message_count, 8)

        executor = MigrationExecutor(connection)
        executor.migrate(previous)
        self.assertEqual(bot_user_model.objects.get(bot=bot, user=user).message_count, 7)

    @staticmethod
    def restore_latest_schema():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())


class TelegramBotSchemaCompatibilityTests(TransactionTestCase):
    def test_wallet_rollback_requires_removing_or_converting_all_new_buttons(self):
        previous = [("botcore", "0027_trc10_transfer_alert")]
        latest = [("botcore", "0028_wallet_buttons_and_recharge_draft")]
        self.addCleanup(TelegramUpdateReceiptMigrationTests.restore_latest_schema)
        old = MigrationExecutor(connection).migrate(previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="钱包测试")
        user = old.get_model("botcore", "TelegramUser").objects.create(telegram_id=42)
        account = old.get_model("botcore", "ShopAccount").objects.create(
            bot=bot, telegram_bot_id=123, user=user, trx_balance_sun=1234567,
        )
        entry = old.get_model("botcore", "ShopLedgerEntry").objects.create(
            account=account, kind="recharge", currency="TRX", amount_sun=1234567, reference="test-credit",
        )
        receipt = old.get_model("botcore", "ShopRechargeRequest").objects.create(
            account=account, tx_id="ab" * 32, receiving_address="T" * 34,
        )
        buttons = old.get_model("botcore", "TelegramBotButton").objects
        buttons.create(bot=bot, text="个人中心", module="profile")
        after = MigrationExecutor(connection).migrate(latest).apps
        drafts = after.get_model("botcore", "ShopRechargeDraft").objects
        draft = drafts.create(
            bot_id=bot.pk, telegram_bot_id=123, telegram_user_id=42, module="profile",
            button_id=buttons.get(module="profile").pk, receiving_address="T" * 34, expires_at=timezone.now(),
        )
        MigrationExecutor(connection).migrate(latest)
        self.assertEqual(drafts.count(), 1)
        for module, enabled in (("orders", True), ("recharge", False), ("balance", False)):
            button = after.get_model("botcore", "TelegramBotButton").objects.create(
                bot_id=bot.pk, text=module, module=module, position=2, enabled=enabled,
            )
            with self.assertRaisesRegex(IrreversibleError, "备份.*改为.*删除"):
                MigrationExecutor(connection).migrate(previous)
            self.assertIn(latest[0], MigrationRecorder(connection).applied_migrations())
            self.assertTrue(drafts.filter(pk=draft.pk).exists())
            button.refresh_from_db()
            self.assertEqual((button.module, button.enabled), (module, enabled))
            entry.refresh_from_db()
            self.assertEqual(entry.amount_sun, 1234567)
            if module == "balance":
                buttons.filter(pk=button.pk).update(module="shop")
            else:
                button.delete()
        MigrationExecutor(connection).migrate(previous)
        self.assertCountEqual(buttons.values_list("module", "enabled"), [("profile", True), ("shop", False)])
        MigrationExecutor(connection).migrate(latest)
        self.assertFalse(drafts.exists())
        self.assertCountEqual(buttons.values_list("module", "enabled"), [("profile", True), ("shop", False)])
        account.refresh_from_db()
        receipt.refresh_from_db()
        entry.refresh_from_db()
        self.assertEqual(entry.amount_sun, 1234567)
        self.assertEqual((account.trx_balance_sun, receipt.status), (1234567, "pending"))

    def test_private_seen_upgrade_marks_only_existing_relationships_and_preserves_counts(self):
        previous = [("botcore", "0025_shop_accounts_orders_and_recharges")]
        target = [("botcore", "0026_telegrambotuser_private_seen")]
        self.addCleanup(TelegramUpdateReceiptMigrationTests.restore_latest_schema)
        before = MigrationExecutor(connection).migrate(previous).apps
        bot = before.get_model("botcore", "TelegramBot").objects.create(name="旧版机器人")
        user = before.get_model("botcore", "TelegramUser").objects.create(telegram_id=42, message_count=8)
        links = before.get_model("botcore", "TelegramBotUser").objects
        existing = links.create(bot=bot, user=user, message_count=7)

        after = MigrationExecutor(connection).migrate(target).apps
        migrated = after.get_model("botcore", "TelegramBotUser").objects
        self.assertTrue(migrated.get(pk=existing.pk).private_seen)
        other = after.get_model("botcore", "TelegramBot").objects.create(name="新机器人")
        new = migrated.create(bot=other, user_id=user.pk)
        MigrationExecutor(connection).migrate(target)
        self.assertFalse(migrated.get(pk=new.pk).private_seen)
        self.assertEqual(migrated.get(pk=existing.pk).message_count, 7)

        MigrationExecutor(connection).migrate(previous)
        self.assertEqual(links.get(pk=existing.pk).message_count, 7)
        self.assertEqual(links.get(pk=new.pk).message_count, 0)
        user.refresh_from_db()
        self.assertEqual(user.message_count, 8)

    def test_shop_rollback_protects_inventory_and_disables_new_buttons(self):
        previous = [("botcore", "0024_profile_and_subscription_preferences")]
        latest = [("botcore", "0025_shop_accounts_orders_and_recharges")]
        self.addCleanup(TelegramUpdateReceiptMigrationTests.restore_latest_schema)
        before = MigrationExecutor(connection).migrate(previous).apps
        bot = before.get_model("botcore", "TelegramBot").objects.create(name="商城机器人")
        after = MigrationExecutor(connection).migrate(latest).apps
        button = after.get_model("botcore", "TelegramBotButton").objects.create(
            bot_id=bot.pk, text="商城", module="shop", placement="keyboard",
        )
        product = after.get_model("botcore", "ShopProduct").objects.create(
            bot_id=bot.pk, name="商品", currency="TRX", price_sun=1_000_000, stock=4,
        )
        with self.assertRaisesRegex(IrreversibleError, "商城仍有数据"):
            MigrationExecutor(connection).migrate(previous)
        product.refresh_from_db()
        self.assertEqual(product.stock, 4)
        # 回退中断后重新加载 0025 的完整模型关系，避免按最新表结构查询旧库。
        historical = MigrationExecutor(connection).loader.project_state(latest).apps
        historical.get_model("botcore", "ShopProduct").objects.filter(pk=product.pk).delete()

        MigrationExecutor(connection).migrate(previous)
        self.assertFalse(before.get_model("botcore", "TelegramBotButton").objects.get(pk=button.pk).enabled)

    def test_subscription_preferences_upgrade_preserves_monitoring_and_disables_profile_on_rollback(self):
        previous = [("botcore", "0023_mysql_text_constraints")]
        target = [("botcore", "0024_profile_and_subscription_preferences")]
        self.addCleanup(TelegramUpdateReceiptMigrationTests.restore_latest_schema)
        old = MigrationExecutor(connection).migrate(previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="监控机器人")
        user = old.get_model("botcore", "TelegramUser").objects.create(telegram_id=87)
        address = old.get_model("botcore", "TronAddress").objects.create(address="T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb")
        started = timezone.now()
        subscription = old.get_model("botcore", "TronSubscription").objects.create(
            bot=bot, telegram_bot_id=17, user=user, address=address, transfer_started_at=started,
            trx_threshold_sun=5_000_001,
        )
        cursor = old.get_model("botcore", "TronBlockCursor").objects.create(next_block=102, last_scanned_block=101)

        new = MigrationExecutor(connection).migrate(target).apps
        migrated = new.get_model("botcore", "TronSubscription").objects.get(pk=subscription.pk)
        self.assertEqual(migrated.remark, "")
        self.assertFalse(migrated.incoming_only)
        self.assertEqual(migrated.trx_threshold_sun, 5_000_001)
        self.assertEqual(migrated.transfer_started_at, started)
        self.assertEqual(new.get_model("botcore", "TronBlockCursor").objects.get(pk=cursor.pk).next_block, 102)
        profile = new.get_model("botcore", "TelegramBotButton").objects.create(
            bot_id=bot.pk, text="个人中心", module="profile", placement="keyboard",
        )

        MigrationExecutor(connection).migrate(previous)
        self.assertFalse(old.get_model("botcore", "TelegramBotButton").objects.get(pk=profile.pk).enabled)

    def test_button_visibility_upgrade_and_rollback_preserve_keyboard_rows(self):
        previous = [("botcore", "0020_telegrambot_button_placement")]
        target = [("botcore", "0021_telegrambot_button_visibility")]
        self.addCleanup(TelegramUpdateReceiptMigrationTests.restore_latest_schema)
        old_apps = MigrationExecutor(connection).migrate(previous).apps
        old_bots = old_apps.get_model("botcore", "TelegramBot").objects
        old_buttons = old_apps.get_model("botcore", "TelegramBotButton").objects
        bot = old_bots.create(name="旧版机器人", enabled=True)
        keyboard = old_buttons.create(
            bot=bot, text="帮助", url="https://example.com/help", placement="keyboard",
        )

        new_apps = MigrationExecutor(connection).migrate(target).apps
        new_bots = new_apps.get_model("botcore", "TelegramBot").objects
        migrated = new_bots.get(pk=bot.pk)
        self.assertTrue(migrated.enabled)
        self.assertTrue(migrated.reply_keyboard_visible)
        self.assertTrue(migrated.inline_buttons_visible)
        new_bots.filter(pk=bot.pk).update(reply_keyboard_visible=False, inline_buttons_visible=False)

        MigrationExecutor(connection).migrate(previous)
        self.assertTrue(old_bots.get(pk=bot.pk).enabled)
        self.assertTrue(old_buttons.filter(pk=keyboard.pk, bot_id=bot.pk, placement="keyboard").exists())

    def test_profile_migration_preserves_legacy_bot_data_and_a_residual_column(self):
        current = [("botcore", "0014_telegram_update_receipt")]
        executor = MigrationExecutor(connection)
        self.addCleanup(TelegramUpdateReceiptMigrationTests.restore_latest_schema)
        executor.migrate(current)
        old_bot_model = executor.loader.project_state(current).apps.get_model("botcore", "TelegramBot")
        enabled = old_bot_model.objects.create(
            name="Enabled bot", enabled=True, username="legacy_bot", telegram_id=9007199254740993,
        )
        disabled = old_bot_model.objects.create(name="Disabled bot", enabled=False)

        residual_migration = ("botcore", "0015_telegrambot_dev_polling_enabled")
        recorder = MigrationRecorder(connection)
        self.assertNotIn(residual_migration, executor.loader.graph.nodes)
        self.assertNotIn(residual_migration, recorder.applied_migrations())

        table = connection.ops.quote_name("botcore_telegrambot")
        column = connection.ops.quote_name("dev_polling_enabled")
        identifier = connection.ops.quote_name("id")
        with connection.cursor() as cursor:
            cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} bool DEFAULT 0 NOT NULL")
        self.addCleanup(self.remove_residual_column)
        recorder.record_applied(*residual_migration)
        self.addCleanup(recorder.record_unapplied, *residual_migration)
        with connection.cursor() as cursor:
            cursor.execute(f"UPDATE {table} SET {column} = 1 WHERE {identifier} = %s", [disabled.pk])

        output = StringIO()
        call_command("migrate", interactive=False, stdout=output)
        self.assertIn("Applying botcore.0015_telegrambot_telegram_name... OK", output.getvalue())
        self.assertIn(residual_migration, recorder.applied_migrations())
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT {column} FROM {table} WHERE {identifier} = %s", [disabled.pk])
            self.assertTrue(cursor.fetchone()[0])
        migrated_bot = TelegramBot.objects.get(pk=enabled.pk)
        self.assertTrue(migrated_bot.enabled)
        self.assertEqual(migrated_bot.name, "Enabled bot")
        self.assertEqual(migrated_bot.username, "legacy_bot")
        self.assertEqual(migrated_bot.telegram_id, 9007199254740993)
        self.assertIsNone(migrated_bot.telegram_name)
        self.assertFalse(TelegramBot.objects.get(pk=disabled.pk).enabled)

        client = APIClient()
        stopped = client.patch(f"/api/bots/{enabled.pk}/", {"enabled": False}, format="json")
        self.assertEqual(stopped.status_code, 200)
        self.assertFalse(TelegramBot.objects.get(pk=enabled.pk).enabled)
        created = client.post("/api/bots/", {"name": "Created on existing schema", "enabled": True}, format="json")
        self.assertEqual(created.status_code, 201)
        self.assertTrue(TelegramBot.objects.get(pk=created.data["id"]).enabled)
        self.assertNotIn("dev_polling_enabled", created.data)

    @staticmethod
    def remove_residual_column():
        table = connection.ops.quote_name("botcore_telegrambot")
        column = connection.ops.quote_name("dev_polling_enabled")
        with connection.cursor() as cursor:
            cursor.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
