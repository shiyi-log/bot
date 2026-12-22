"""验证降级不能提前丢弃尚未同步的 Telegram 等待期限。"""

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext


class SentinelRetryRollbackTests(TransactionTestCase):
    current = [("botcore", "0061_sentinel_retry_pending")]
    previous = [("botcore", "0060_network_controls")]

    def test_pending_retry_blocks_drop_before_any_earlier_migration(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        apps = executor.migrate(self.current).apps
        settings = apps.get_model("botcore", "TronFreezeSettings").objects
        apps.get_model("botcore", "NetworkSwitch").objects.create(key="tron", enabled=False, version=1)
        pending = '{"sentinel_retry:301":"2099-01-01T00:00:00+00:00"}'
        settings.create(pk=1, sentinel_retry_pending=pending)
        # 多步回退必须在删列前拒绝，不能依赖后续 0060 的网络设置保护。
        for target in ([("botcore", "0059_shop_balance_adjustments")], self.previous):
            with self.subTest(target=target):
                with CaptureQueriesContext(connection) as queries, self.assertRaisesRegex(IrreversibleError, "限流"):
                    MigrationExecutor(connection).migrate(target)
                for query in queries:
                    self.assertNotRegex(query["sql"], r"(?i)^\s*(ALTER|DROP|CREATE|RENAME)\b")
                self.assertEqual(MigrationExecutor(connection).migration_plan(self.current), [])
                self.assertEqual(settings.get(pk=1).sentinel_retry_pending, pending)

        # 模拟同步确认后正常清空。已保存的网络设置不妨碍只回退 0061。
        settings.update(sentinel_retry_pending=None)
        MigrationExecutor(connection).migrate(self.previous)
        self.assertEqual(MigrationExecutor(connection).migration_plan(self.previous), [])
        MigrationExecutor(connection).migrate(self.current)
        self.assertIsNone(settings.get(pk=1).sentinel_retry_pending)
