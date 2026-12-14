"""验证全局资源阈值升级和回退均保留已有订阅的个人阈值。"""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class ResourceDefaultsMigrationTests(TransactionTestCase):
    previous = [("botcore", "0035_id_query_buttons")]
    target = [("botcore", "0036_default_resource_thresholds")]

    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_existing_settings_and_personal_thresholds_survive_upgrade_and_rollback(self):
        self.addCleanup(self.restore_schema)
        old = MigrationExecutor(connection).migrate(self.previous).apps
        old.get_model("botcore", "BotSettings").objects.create(tron_poll_interval=77)
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="原机器人", telegram_id=123)
        user = old.get_model("botcore", "TelegramUser").objects.create(telegram_id=42)
        address = old.get_model("botcore", "TronAddress").objects.create(address="T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb")
        old.get_model("botcore", "TronSubscription").objects.create(
            bot=bot, telegram_bot_id=123, user=user, address=address, energy_threshold=0, bandwidth_threshold=55,
        )

        new = MigrationExecutor(connection).migrate(self.target).apps
        settings = new.get_model("botcore", "BotSettings").objects.get()
        self.assertEqual(settings.tron_poll_interval, 77)
        self.assertEqual((settings.tron_default_energy_threshold, settings.tron_default_bandwidth_threshold), (1, 1))
        settings.tron_default_energy_threshold = 200
        settings.save(update_fields=["tron_default_energy_threshold"])
        subscription = new.get_model("botcore", "TronSubscription").objects.get()
        self.assertEqual((subscription.energy_threshold, subscription.bandwidth_threshold), (0, 55))

        restored = MigrationExecutor(connection).migrate(self.previous).apps
        self.assertEqual(restored.get_model("botcore", "BotSettings").objects.get().tron_poll_interval, 77)
        subscription = restored.get_model("botcore", "TronSubscription").objects.get()
        self.assertEqual((subscription.energy_threshold, subscription.bandwidth_threshold), (0, 55))
