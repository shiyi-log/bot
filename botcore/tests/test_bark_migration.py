"""升级和回退仅增减个人推送配置及其独立队列。"""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class BarkMigrationTests(TransactionTestCase):
    previous = [("botcore", "0037_button_parent")]
    target = [("botcore", "0038_bark_notifications")]

    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_existing_users_and_subscriptions_do_not_opt_in_during_upgrade(self):
        self.addCleanup(self.restore_schema)
        old = MigrationExecutor(connection).migrate(self.previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="旧机器人", telegram_id=1001)
        user = old.get_model("botcore", "TelegramUser").objects.create(telegram_id=1002)
        address = old.get_model("botcore", "TronAddress").objects.create(address="SyntheticAddress")
        subscriptions = old.get_model("botcore", "TronSubscription").objects
        original = subscriptions.create(bot=bot, telegram_bot_id=1001, user=user, address=address)
        expected = subscriptions.values().get(pk=original.pk)

        current = MigrationExecutor(connection).migrate(self.target).apps
        MigrationExecutor(connection).migrate(self.target)
        bindings = current.get_model("botcore", "BarkBinding").objects
        self.assertFalse(bindings.exists())
        self.assertFalse(current.get_model("botcore", "BarkPersonalNotice").objects.exists())
        self.assertEqual(current.get_model("botcore", "TronSubscription").objects.values().get(pk=original.pk), expected)
        MigrationExecutor(connection).migrate(self.previous)
        self.assertEqual(subscriptions.values().get(pk=original.pk), expected)
