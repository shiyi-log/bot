from datetime import timedelta

from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone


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
