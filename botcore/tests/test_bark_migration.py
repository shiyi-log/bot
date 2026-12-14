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


class NotificationMergeMigrationTests(TransactionTestCase):
    base = [("botcore", "0036_default_resource_thresholds")]
    merged = [("botcore", "0040_merge_button_notifications")]

    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def upgrade_from(self, migration, module):
        self.addCleanup(self.restore_schema)
        MigrationExecutor(connection).migrate(self.base)
        old = MigrationExecutor(connection).migrate([("botcore", migration)]).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="菜单升级", telegram_id=111)
        buttons = old.get_model("botcore", "TelegramBotButton").objects
        root = buttons.create(bot_id=bot.pk, text="原入口", module=module)
        if module == "menu":
            buttons.create(bot_id=bot.pk, text="通知", module="notifications", parent_id=root.pk)
        executor = MigrationExecutor(connection)
        executor.loader.check_consistent_history(connection)
        state = executor.migrate(self.merged)
        model = state.apps.get_model("botcore", "TelegramBotButton")
        self.assertTrue({"notifications", "menu"} <= dict(model._meta.get_field("module").choices).keys())
        self.assertEqual(model.objects.get(pk=root.pk).module, module)
        if module == "menu":
            self.assertEqual(model.objects.get(parent_id=root.pk).module, "notifications")
        self.assertEqual(MigrationExecutor(connection).migration_plan(self.merged), [])

    def test_upgrade_from_main_preserves_notifications_entry(self):
        self.upgrade_from("0037_notification_switches", "notifications")

    def test_upgrade_from_personal_bark_preserves_menu_tree(self):
        self.upgrade_from("0039_notification_switches", "menu")
