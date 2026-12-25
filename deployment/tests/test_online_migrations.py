import fcntl
import os
import sqlite3
import sys
from contextlib import closing
from importlib import import_module
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from bot_deploy import online_migrations
from bot_deploy.migrations import main as check
from django.db import connection, migrations, models
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import SimpleTestCase, TestCase, TransactionTestCase

from .migration_fixtures import bot_graph_before, migrate_bot_schema, use_0057_history

MIGRATION = ("botcore", "0055_add_support_relay_index")
PREVIEW = ("botcore", "0056_bark_personal_preview")
SINGLE = ("botcore", "0057_single_recipient")
EXTENSIONS = (MIGRATION, PREVIEW, SINGLE)
Expansion = import_module("botcore.migrations." + MIGRATION[1]).Migration
INDEX = "support_relay_due_idx"
TABLE = "botcore_privatesupporttask"


def drop_extensions(cursor):
    cursor.execute("ALTER TABLE botcore_telegrambroadcast DROP COLUMN private_user_id")
    cursor.execute("ALTER TABLE botcore_barkpersonalnotice DROP COLUMN private_preview")
    cursor.execute(f'DROP INDEX "{INDEX}"')


class OnlinePolicyTests(SimpleTestCase):
    def test_marker_cannot_authorize_custom_or_non_additive_operations(self):
        class CustomIndex(models.Index):
            pass

        class CustomOperation(migrations.AddIndex):
            pass

        class CustomField(models.TextField):
            pass

        migration = Expansion(*MIGRATION)
        self.assertTrue(online_migrations.is_online_migration(migration))
        for attribute, value in (
            ("bot_online", False), ("bot_online", 1), ("atomic", False),
            ("replaces", [("botcore", "prior")]), ("operations", []),
        ):
            with self.subTest(attribute=attribute), patch.object(Expansion, attribute, value):
                self.assertFalse(online_migrations.is_online_migration(Expansion(*MIGRATION)))

        index = models.Index(fields=["status"], name="test_idx")
        for operation in (
            migrations.RunPython(migrations.RunPython.noop),
            migrations.RunSQL("SELECT 1"),
            migrations.RemoveField("privatesupporttask", "status"),
            CustomOperation("privatesupporttask", index),
            migrations.AddIndex("privatesupporttask", CustomIndex(fields=["status"], name="test_idx")),
            migrations.AddIndex("privatesupporttask", models.Index(
                fields=["status"], name="test_idx", condition=models.Q(status="pending"),
            )),
            migrations.AddIndex("privatesupporttask", models.Index(models.F("status"), name="test_idx")),
            migrations.AddIndex("privatesupporttask", models.Index(
                fields=["status"], name="test_idx", include=["id"],
            )),
        ):
            with self.subTest(operation=operation):
                migration.operations = [*Expansion.operations, operation]
                self.assertFalse(online_migrations.is_online_migration(migration))

        for field in (
            models.TextField(), models.IntegerField(null=True, primary_key=True),
            models.TextField(null=True, unique=True), models.TextField(null=True, db_index=True),
            models.TextField(null=True, default=None), models.IntegerField(null=True, db_default=0),
            models.DateTimeField(null=True, auto_now_add=True), models.DateField(null=True, auto_now=True),
            models.ForeignKey("botcore.TelegramBot", null=True, on_delete=models.CASCADE),
            models.PositiveIntegerField(null=True), models.JSONField(null=True), CustomField(null=True),
        ):
            with self.subTest(field=field):
                migration.operations = [migrations.AddField("privatesupporttask", "new_field", field)]
                self.assertFalse(online_migrations.is_online_migration(migration))


@skipUnless(connection.vendor == "sqlite", "托管在线迁移只支持 SQLite。")
class SentinelRetryMigrationTests(TransactionTestCase):
    def setUp(self):
        previous = migrate_bot_schema(self, "0060_network_controls")
        self.config = previous.get_model("botcore", "TronFreezeSettings").objects.create(pending_enabled=True)
        self.enterContext(bot_graph_before("0062"))
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(
            os.environ, SQLITE_NAME=str(connection.settings_dict["NAME"]), BOT_DEPLOY_ROOT=root,
        ))

    def test_failed_migration_record_rolls_back_column_and_preserves_source(self):
        with patch.object(MigrationExecutor, "record_migration", return_value=None):
            self.assertEqual(check("online"), 1)
        self.assertEqual(check("plan"), 4)
        self.config.refresh_from_db()
        self.assertTrue(self.config.pending_enabled)
        self.assertEqual(check("online"), 0)

    def test_online_upgrade_preserves_existing_sources_and_replay_keeps_pending_waits(self):
        self.assertEqual(check("plan"), 4)
        self.assertEqual(check("online"), 0)
        apps = MigrationExecutor(connection).loader.project_state([("botcore", "0061_sentinel_retry_pending")]).apps
        settings = apps.get_model("botcore", "TronFreezeSettings").objects
        row = settings.get(pk=1)
        self.assertTrue(row.pending_enabled)
        self.assertEqual(row.version, self.config.version)
        self.assertIsNone(row.sentinel_retry_pending)
        pending = '{"sentinel_retry:301":"2030-01-01T00:00:00+00:00"}'
        settings.update(sentinel_retry_pending=pending)
        self.assertEqual(check("online"), 0)
        self.assertEqual(check("plan"), 0)
        with bot_graph_before("0061"):
            self.assertEqual(check("rollback-plan"), 2)
            self.assertEqual(check("rollback"), 2)
        with self.assertRaisesMessage(IrreversibleError, "待同步"):
            MigrationExecutor(connection).migrate([("botcore", "0060_network_controls")])
        self.assertEqual(settings.get(pk=1).sentinel_retry_pending, pending)


@skipUnless(connection.vendor == "sqlite", "托管在线迁移只支持 SQLite。")
class BotPollingGenerationMigrationTests(TransactionTestCase):
    def setUp(self):
        previous = migrate_bot_schema(self, "0061_sentinel_retry_pending")
        self.bot = previous.get_model("botcore", "TelegramBot").objects.create(name="保留启用", enabled=True)
        self.enterContext(bot_graph_before("0063"))
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(
            os.environ, SQLITE_NAME=str(connection.settings_dict["NAME"]), BOT_DEPLOY_ROOT=root,
        ))

    def test_online_upgrade_replay_preserves_stop_generation_and_rejects_older_target(self):
        self.assertEqual(check("plan"), 4)
        self.assertEqual(check("online"), 0)
        apps = MigrationExecutor(connection).loader.project_state().apps
        bots = apps.get_model("botcore", "TelegramBot").objects
        current = bots.get(pk=self.bot.pk)
        self.assertTrue(current.enabled)
        self.assertEqual(current.updated_at, self.bot.updated_at)
        self.assertIsNone(current.polling_generation)
        generation = uuid4()
        bots.filter(pk=self.bot.pk).update(enabled=False, polling_generation=generation)
        self.assertEqual(check("online"), 0)
        self.assertEqual(check("plan"), 0)
        with bot_graph_before("0062"):
            self.assertEqual(check("rollback-plan"), 2)
            self.assertEqual(check("rollback"), 2)
        current.refresh_from_db()
        self.assertFalse(current.enabled)
        self.assertEqual(current.polling_generation, generation)

    def test_missing_migration_record_rolls_back_new_column_and_permits_retry(self):
        with patch.object(MigrationExecutor, "record_migration", return_value=None):
            self.assertEqual(check("online"), 1)
        self.assertEqual(check("plan"), 4)
        self.bot.refresh_from_db()
        self.assertTrue(self.bot.enabled)
        self.assertEqual(check("online"), 0)


@skipUnless(connection.vendor == "sqlite", "托管在线迁移只支持 SQLite。")
class OnlineMigrationTests(TestCase):
    def setUp(self):
        use_0057_history(self)
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(
            os.environ, SQLITE_NAME=str(connection.settings_dict["NAME"]), BOT_DEPLOY_ROOT=str(self.root),
        ))
        self.recorder = MigrationRecorder(connection)
        for key in reversed(EXTENSIONS):
            self.recorder.record_unapplied(*key)
        with connection.cursor() as cursor:
            drop_extensions(cursor)

    def assert_pending(self):
        self.assertTrue(set(EXTENSIONS).isdisjoint(self.recorder.applied_migrations()))
        with connection.cursor() as cursor:
            cursor.execute("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = %s", [INDEX])
            self.assertIsNone(cursor.fetchone())
            for table, column in (
                ("botcore_telegrambroadcast", "private_user_id"), ("botcore_barkpersonalnotice", "private_preview"),
            ):
                cursor.execute("SELECT 1 FROM pragma_table_xinfo(%s) WHERE name = %s", [table, column])
                self.assertIsNone(cursor.fetchone())

    def test_plan_is_read_only_and_online_is_idempotent(self):
        changes = connection.connection.total_changes
        self.assertEqual(check("plan"), 4)
        self.assertEqual(check("rollback-plan"), 2)
        self.assertEqual(connection.connection.total_changes, changes)
        self.assertFalse((self.root / ".schema.lock").exists())
        self.assert_pending()
        self.assertEqual(check("online"), 0)
        self.assertEqual(check("plan"), 0)
        self.assertEqual(check("online"), 0)
        for app, name in EXTENSIONS:
            self.assertEqual(self.recorder.migration_qs.filter(app=app, name=name).count(), 1)
        with connection.cursor() as cursor:
            cursor.execute("SELECT name FROM pragma_index_info(%s) ORDER BY seqno", [INDEX])
            self.assertEqual(cursor.fetchall(), [("status",), ("next_attempt_at",)])
            cursor.execute(
                'SELECT lower(type), "notnull", dflt_value, pk, hidden '
                'FROM pragma_table_xinfo(%s) WHERE name = %s', ["botcore_telegrambroadcast", "private_user_id"],
            )
            self.assertEqual(cursor.fetchone(), ("bigint", 0, None, 0, 0))

    def test_conflicting_single_column_prevents_partial_installation(self):
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE botcore_telegrambroadcast ADD COLUMN private_user_id TEXT")
            self.assertEqual(check("plan"), 2)
            self.assertEqual(check("online"), 2)
            cursor.execute("ALTER TABLE botcore_telegrambroadcast DROP COLUMN private_user_id")
        self.assert_pending()
        self.assertEqual(check("online"), 0)
        self.recorder.record_unapplied(*SINGLE)
        self.assertEqual(check("plan"), 2)
        self.assertEqual(check("online"), 2)

    def test_unmarked_and_mixed_operations_never_run(self):
        with patch.object(Expansion, "bot_online", False):
            self.assertEqual(check("plan"), 3)
            self.assertEqual(check("online"), 3)
        with patch.object(Expansion, "operations", [*Expansion.operations, migrations.RunSQL("SELECT 1")]):
            self.assertEqual(check("plan"), 3)
            self.assertEqual(check("online"), 3)
        self.assert_pending()

    def test_nullable_column_and_index_are_one_transaction(self):
        field = migrations.AddField(
            "privatesupporttask", "relay_note", models.TextField(null=True), preserve_default=False,
        )
        with patch.object(Expansion, "operations", [field, *Expansion.operations]), connection.cursor() as cursor:
            self.assertEqual(check("plan"), 4)
            with patch.object(MigrationExecutor, "record_migration", return_value=None):
                self.assertEqual(check("online"), 1)
            self.assert_pending()
            cursor.execute("SELECT name FROM pragma_table_info(%s) WHERE name = 'relay_note'", [TABLE])
            self.assertIsNone(cursor.fetchone())
            self.assertEqual(check("online"), 0)
            cursor.execute(
                'SELECT "notnull", dflt_value FROM pragma_table_info(%s) WHERE name = %s', [TABLE, "relay_note"],
            )
            self.assertEqual(cursor.fetchone(), (0, None))
            self.assertEqual(check("online"), 0)
            cursor.execute(f'ALTER TABLE "{TABLE}" DROP COLUMN relay_note')
            self.assertEqual(check("online"), 2)

    def test_ledger_does_not_mask_missing_or_incorrect_index(self):
        self.recorder.record_applied(*MIGRATION)
        self.assertEqual(check("plan"), 2)
        self.assertEqual(check("online"), 2)
        with connection.cursor() as cursor:
            cursor.execute(f'CREATE INDEX "{INDEX}" ON "{TABLE}" ("status")')
        self.assertEqual(check("online"), 2)

    def test_orphaned_index_and_duplicate_ledger_entries_do_not_authorize_a_retry(self):
        self.assertEqual(check("online"), 0)
        self.recorder.record_applied(*MIGRATION)
        self.assertEqual(check("online"), 2)
        self.recorder.record_unapplied(*MIGRATION)
        self.assertEqual(check("plan"), 2)
        self.assertEqual(check("online"), 2)
        self.assertNotIn(MIGRATION, self.recorder.applied_migrations())

    def test_inflight_request_or_timeout_leaves_a_retriable_plan(self):
        with (self.root / ".schema.lock").open("a+b") as shared:
            fcntl.flock(shared, fcntl.LOCK_SH)
            with patch.object(online_migrations, "SCHEMA_WAIT_SECONDS", 0):
                self.assertEqual(check("online"), 1)
            self.assert_pending()
        with patch.object(online_migrations, "TRANSACTION_SECONDS", 0):
            self.assertEqual(check("online"), 1)
        self.assert_pending()
        self.assertEqual(check("online"), 0)

    def test_history_changed_before_write_is_rejected(self):
        execute = online_migrations.execute

        def raced(executor, steps, version):
            self.recorder.record_applied("botcore", "future_migration")
            execute(executor, steps, version)

        with patch.object(online_migrations, "execute", raced):
            self.assertEqual(check("online"), 1)
        self.assert_pending()
        self.assertEqual(check("online"), 2)

    def test_schema_changed_before_write_is_rejected(self):
        execute = online_migrations.execute

        def raced(executor, steps, version):
            with connection.cursor() as cursor:
                cursor.execute("CREATE TABLE other_change(value TEXT)")
            execute(executor, steps, version)

        with patch.object(online_migrations, "execute", raced):
            self.assertEqual(check("online"), 1)
        self.assert_pending()
        self.assertEqual(check("online"), 0)


@skipUnless(connection.vendor == "sqlite", "托管在线迁移只支持 SQLite。")
class OnlineCommandTests(TransactionTestCase):
    def test_standalone_command_with_concurrent_sqlite_writer_and_reader(self):
        root = Path(__file__).resolve().parents[2]
        with TemporaryDirectory() as directory:
            database = Path(directory) / "shared file.sqlite3"
            # 子进程独立加载 Django，只向它提供截至 0057 的迁移包。
            package = Path(directory) / "migrations_0057"
            package.mkdir()
            (package / "__init__.py").touch()
            for migration in (root / "botcore/migrations").glob("[0-9]*.py"):
                if migration.name < "0058":
                    (package / migration.name).symlink_to(migration)
            (Path(directory) / "settings_0057.py").write_text(
                "from config.settings import *\nMIGRATION_MODULES = {'botcore': 'migrations_0057'}\n"
            )
            env = {
                **os.environ, "SQLITE_NAME": str(database), "BOT_DEPLOY_ROOT": directory,
                "DJANGO_SETTINGS_MODULE": "settings_0057",
                "PYTHONPATH": os.pathsep.join((directory, str(root / "deployment"), os.getenv("PYTHONPATH", ""))),
                "DATABASE_URL": "", "PYTHON_DOTENV_DISABLED": "1",
                "ENABLE_TELEGRAM_NETWORK": "0", "ENABLE_TELEGRAM_ACCOUNT_NETWORK": "0", "ENABLE_TRON_NETWORK": "0",
                "ENABLE_AWS_LIGHTSAIL_NETWORK": "0", "ENABLE_PRIVATE_NOTICE_NETWORK": "0", "ENABLE_BARK_NETWORK": "0",
                "ENABLE_PRICE_888_NETWORK": "0",
            }
            command = [sys.executable, "-m", "bot_deploy.migrations", "online"]
            self.assertEqual(run(command, cwd=root, env=env, timeout=30).returncode, 1)
            self.assertFalse(database.exists())
            old = migrate_bot_schema(self, "0054_bark_setup_draft_activation")
            with closing(sqlite3.connect(database)) as writer:
                bot = old.get_model("botcore", "TelegramBot").objects.create(name="测试", telegram_id=9001)
                old_batch = old.get_model("botcore", "TelegramBroadcast").objects.create(
                    request_id=uuid4(), bot=bot, telegram_bot_id=bot.telegram_id, text="旧版群发",
                )
                connection.connection.backup(writer)
                writer.execute("PRAGMA journal_mode=DELETE")
                writer.execute("CREATE TABLE old_writes(value TEXT)")
                writer.execute("INSERT INTO old_writes VALUES ('before')")
                writer.commit()
                writer.execute("BEGIN IMMEDIATE")
                self.assertEqual(run(command, cwd=root, env=env, timeout=30).returncode, 1)
                writer.execute("INSERT INTO old_writes VALUES ('during')")
                writer.commit()
                self.assertIsNone(writer.execute("SELECT 1 FROM sqlite_master WHERE name=?", [INDEX]).fetchone())
                # 回滚日志模式下读事务允许先执行 DDL，却会在最终提交时阻塞写入。
                writer.execute("BEGIN")
                version = writer.execute("PRAGMA schema_version").fetchone()
                writer.execute("SELECT COUNT(*) FROM django_migrations").fetchone()
                self.assertEqual(run(command, cwd=root, env=env, timeout=30).returncode, 1)
                writer.rollback()
                self.assertEqual(writer.execute("PRAGMA schema_version").fetchone(), version)
                self.assertIsNone(writer.execute("SELECT 1 FROM sqlite_master WHERE name=?", [INDEX]).fetchone())
                self.assertIsNone(writer.execute("SELECT 1 FROM django_migrations WHERE app=? AND name=?",
                                                 MIGRATION).fetchone())
                self.assertEqual(run(command, cwd=root, env=env, timeout=30).returncode, 0)
                writer.execute("INSERT INTO old_writes VALUES ('after')")
                self.assertEqual(writer.execute("SELECT value FROM old_writes ORDER BY rowid").fetchall(),
                                 [("before",), ("during",), ("after",)])
                for key in EXTENSIONS:
                    self.assertEqual(writer.execute(
                        "SELECT COUNT(*) FROM django_migrations WHERE app=? AND name=?", key,
                    ).fetchone(), (1,))
                self.assertEqual(writer.execute(
                    "SELECT text, private_user_id FROM botcore_telegrambroadcast WHERE id=?", (old_batch.pk,),
                ).fetchone(), ("旧版群发", None))
                self.assertIsNotNone(writer.execute("SELECT 1 FROM sqlite_master WHERE name=?", [INDEX]).fetchone())
