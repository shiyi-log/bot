"""验证仅在回退预检中保留已登记且结构一致的客服索引。"""

from unittest import skipUnless
from unittest.mock import patch

from bot_deploy.compatibility import can_keep_expansion
from bot_deploy.migrations import _check
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.test import TestCase

RELAY_INDEX = ("botcore", "0055_add_support_relay_index")


@skipUnless(connection.vendor == "sqlite", "托管部署只支持 SQLite。")
class RetainedExpansionTests(TestCase):
    def test_only_rollback_plan_recognizes_retained_expansion(self):
        load = MigrationLoader.load_disk

        def old_graph(loader):
            load(loader)
            loader.disk_migrations.pop(RELAY_INDEX)

        with patch.object(MigrationLoader, "load_disk", old_graph):
            before = connection.connection.total_changes
            self.assertEqual(_check(connection, "rollback-plan"), 0)
            for operation in ("plan", "online", "rollback", "upgrade"):
                self.assertEqual(_check(connection, operation), 2)
            self.assertEqual(connection.connection.total_changes, before)
            MigrationRecorder(connection).record_applied("botcore", "unknown")
            self.assertEqual(_check(connection, "rollback-plan"), 2)

    def test_missing_parent_blocks_retained_index(self):
        MigrationRecorder(connection).record_unapplied("botcore", "0054_bark_setup_draft_activation")
        self.assertFalse(can_keep_expansion(connection, {RELAY_INDEX}))

    def test_duplicate_expansion_is_not_accepted_by_the_old_graph(self):
        MigrationRecorder(connection).record_applied(*RELAY_INDEX)
        self.assertFalse(can_keep_expansion(connection, {RELAY_INDEX}))

    def test_rejects_missing_wrong_or_unique_index(self):
        with connection.cursor() as cursor:
            for statement in (
                'CREATE INDEX "support_relay_due_idx" ON "botcore_privatesupporttask" ("next_attempt_at", "status")',
                'CREATE UNIQUE INDEX "support_relay_due_idx" ON "botcore_privatesupporttask" ("status", "next_attempt_at")',
            ):
                cursor.execute("DROP INDEX support_relay_due_idx")
                self.assertFalse(can_keep_expansion(connection, {RELAY_INDEX}))
                cursor.execute(statement)
                self.assertFalse(can_keep_expansion(connection, {RELAY_INDEX}))
