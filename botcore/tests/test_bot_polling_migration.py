"""隔离验证单机停机版本的扩展与回退，迁移时没有活动轮询。"""

from uuid import uuid4

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class PollingGenerationMigrationTests(TransactionTestCase):
    previous = [("botcore", "0061_sentinel_retry_pending")]
    current = [("botcore", "0062_telegrambot_polling_generation")]

    def test_existing_intent_receipts_and_welcome_survive_upgrade_replay_and_rollback(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        old = executor.migrate(self.previous).apps
        bots = old.get_model("botcore", "TelegramBot").objects
        first = bots.create(name="保留运行", enabled=True, welcome_enabled=False)
        other = bots.create(name="保留停止", enabled=False)
        receipts = old.get_model("botcore", "TelegramUpdateReceipt").objects
        pending = [{"text": "合成待发回复"}]
        receipts.create(bot_id=first.pk, telegram_bot_id=101, update_id=77, pending_replies=pending)
        new = MigrationExecutor(connection).migrate(self.current).apps
        upgraded = new.get_model("botcore", "TelegramBot").objects
        self.assertIsNone(upgraded.get(pk=first.pk).polling_generation)
        self.assertIsNone(upgraded.get(pk=other.pk).polling_generation)
        self.assertEqual(upgraded.get(pk=first.pk).updated_at, first.updated_at)
        generation = uuid4()
        upgraded.filter(pk=first.pk).update(polling_generation=generation)
        MigrationExecutor(connection).migrate(self.current)
        self.assertEqual(upgraded.get(pk=first.pk).polling_generation, generation)
        MigrationExecutor(connection).migrate(self.previous)
        self.assertFalse(bots.get(pk=other.pk).enabled)
        self.assertTrue(bots.get(pk=first.pk).enabled)
        self.assertFalse(bots.get(pk=first.pk).welcome_enabled)
        self.assertEqual(receipts.get(bot_id=first.pk, update_id=77).pending_replies, pending)
        MigrationExecutor(connection).migrate(self.current)
        self.assertIsNone(upgraded.get(pk=first.pk).polling_generation)
