"""网络许可与连接配置的升级、重试和回退保护。"""

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from botcore.crypto import encrypt_text


class NetworkMigrationTests(TransactionTestCase):
    previous = [("botcore", "0059_shop_balance_adjustments")]
    current = [("botcore", "0060_network_controls")]

    def setUp(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        legacy = executor.migrate(self.previous).apps
        self.module = legacy.get_model("botcore", "ModuleSwitch").objects.create(
            key="telegram_account_network", enabled=False, version=3,
        )
        apps = MigrationExecutor(connection).migrate(self.current).apps
        self.switches = apps.get_model("botcore", "NetworkSwitch").objects
        self.options = apps.get_model("botcore", "NetworkOption").objects
        self.heartbeats = apps.get_model("botcore", "NetworkHeartbeat").objects

    def test_upgrade_without_saved_decisions_can_roll_back_and_be_reapplied(self):
        # 不把执行迁移的进程环境写死到旧部署，手动登录仍沿用原模块设置。
        self.assertFalse(self.switches.exists())
        self.assertFalse(self.options.exists())
        self.switches.create(key="telegram", enabled=False, version=0)
        self.heartbeats.create(key="supervisor", state="running", generation="test", heartbeat_at=timezone.now())
        for target in (self.previous, self.current, self.current):
            MigrationExecutor(connection).migrate(target)
            self.assertEqual(MigrationExecutor(connection).migration_plan(target), [])
            self.module.refresh_from_db()
            self.assertEqual((self.module.enabled, self.module.version), (False, 3))
        self.assertFalse(self.switches.exists())
        self.assertFalse(self.heartbeats.exists())

    def assert_rollback_blocked(self):
        with CaptureQueriesContext(connection) as queries, self.assertRaisesRegex(IrreversibleError, "网络"):
            MigrationExecutor(connection).migrate(self.previous)
        for query in queries:
            self.assertNotRegex(query["sql"], r"(?i)^\s*(ALTER|DROP|CREATE|RENAME)\b")
        self.assertEqual(MigrationExecutor(connection).migration_plan(self.current), [])

    def test_explicit_off_and_on_are_both_preserved_on_refused_rollback(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                row = self.switches.create(key="tron", enabled=enabled)
                self.assert_rollback_blocked()
                row.refresh_from_db()
                self.assertEqual((row.enabled, row.version), (enabled, 1))
                row.delete()

    def test_explicitly_cleared_connection_still_overrides_environment_on_refused_rollback(self):
        ciphertext = encrypt_text('{"key":"smtp","data":{}}')
        self.options.create(key="smtp", ciphertext=ciphertext)
        self.assert_rollback_blocked()
        self.assertEqual(self.options.get().ciphertext, ciphertext)
