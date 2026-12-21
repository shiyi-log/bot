"""验证旧版只保留历史、结构和已存数据均可兼容的扩展。"""

from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from bot_deploy.compatibility import can_keep_expansion
from bot_deploy.migrations import _check
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.test import TestCase, override_settings
from django.utils import timezone

from botcore.models import BarkBinding, BarkPersonalNotice, TelegramBot, TelegramBroadcast, TelegramUser
from botcore.private_notices.models import NoticePreference
from botcore.services.bark_content import apply_content_change, content_owner

RELAY_INDEX = ("botcore", "0055_add_support_relay_index")
PREVIEW = ("botcore", "0056_bark_personal_preview")
SINGLE = ("botcore", "0057_single_recipient")
EXTENSIONS = (RELAY_INDEX, PREVIEW, SINGLE)


def old_graph(missing):
    load = MigrationLoader.load_disk

    def without_extensions(loader):
        load(loader)
        for key in missing:
            loader.disk_migrations.pop(key)

    return patch.object(MigrationLoader, "load_disk", without_extensions)


@skipUnless(connection.vendor == "sqlite", "托管部署只支持 SQLite。")
class RetainedExpansionTests(TestCase):
    @override_settings(CONFIG_ENCRYPTION_KEY="synthetic-test-key")
    def test_unconfirmed_device_blocks_legacy_menu_without_key_review(self):
        binding = BarkBinding.objects.create(
            bot=TelegramBot.objects.create(name="测试", telegram_id=9001), telegram_bot_id=9001,
            user=TelegramUser.objects.create(telegram_id=9002), device_key="synthetic", enabled=False,
        )
        preference = NoticePreference.objects.create(
            **content_owner(binding), rules={"bark_pending_device": binding.version.hex},
        )
        for first in range(len(EXTENSIONS)):
            with self.subTest(first=first), old_graph(EXTENSIONS[first:]):
                self.assertEqual(_check(connection, "rollback-plan"), 2)
        preference.rules = {}
        preference.save(update_fields=["rules"])
        with old_graph(EXTENSIONS):
            self.assertEqual(_check(connection, "rollback-plan"), 0)

    def test_single_recipient_blocks_only_older_versions_and_preserves_every_batch(self):
        bot = TelegramBot.objects.create(name="测试", telegram_id=9001)
        batch = TelegramBroadcast.objects.create(
            request_id=uuid4(), bot=bot, telegram_bot_id=bot.telegram_id, text="普通群发",
        )
        for first in range(len(EXTENSIONS)):
            with self.subTest(first=first), old_graph(EXTENSIONS[first:]):
                self.assertEqual(_check(connection, "rollback-plan"), 0)
        single = TelegramBroadcast.objects.create(
            request_id=uuid4(), bot=bot, telegram_bot_id=bot.telegram_id,
            text="单人通知", private_user_id=73, cancelled_at=timezone.now(),
        )
        before = connection.connection.total_changes
        for first in range(len(EXTENSIONS)):
            with self.subTest(first=first), old_graph(EXTENSIONS[first:]):
                self.assertEqual(_check(connection, "rollback-plan"), 5)
        self.assertEqual(_check(connection, "rollback-plan"), 0)
        self.assertEqual(connection.connection.total_changes, before)
        self.assertEqual(
            list(TelegramBroadcast.objects.order_by("pk").values_list("pk", "private_user_id")),
            [(batch.pk, None), (single.pk, 73)],
        )

    def test_deleted_single_record_cannot_hide_column_from_either_old_graph(self):
        MigrationRecorder(connection).record_unapplied(*SINGLE)
        for first in range(len(EXTENSIONS)):
            with self.subTest(first=first), old_graph(EXTENSIONS[first:]):
                self.assertEqual(_check(connection, "rollback-plan"), 2)

    def test_single_rollback_requires_exact_history_and_matching_nullable_bigint(self):
        self.assertFalse(can_keep_expansion(connection, {RELAY_INDEX, SINGLE}))
        self.assertFalse(can_keep_expansion(connection, {PREVIEW}))
        with old_graph([SINGLE]), connection.cursor() as cursor:
            self.assertEqual(_check(connection, "rollback-plan"), 0)
            for definition in ("INTEGER", "BIGINT DEFAULT 0", "BIGINT NOT NULL"):
                cursor.execute("ALTER TABLE botcore_telegrambroadcast DROP COLUMN private_user_id")
                self.assertEqual(_check(connection, "rollback-plan"), 2)
                cursor.execute(f"ALTER TABLE botcore_telegrambroadcast ADD COLUMN private_user_id {definition}")
                self.assertEqual(_check(connection, "rollback-plan"), 2)

    def test_duplicate_single_record_rejects_rollback(self):
        MigrationRecorder(connection).record_applied(*SINGLE)
        with old_graph([SINGLE]):
            self.assertEqual(_check(connection, "rollback-plan"), 2)

    def test_earlier_databases_keep_their_own_extensions(self):
        with connection.cursor() as cursor:
            for key, table, column in (
                (SINGLE, "botcore_telegrambroadcast", "private_user_id"),
                (PREVIEW, "botcore_barkpersonalnotice", "private_preview"),
            ):
                MigrationRecorder(connection).record_unapplied(*key)
                cursor.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
                with old_graph(EXTENSIONS):
                    self.assertEqual(_check(connection, "rollback-plan"), 0)

    def test_only_rollback_plan_recognizes_retained_expansion(self):
        with old_graph(EXTENSIONS):
            before = connection.connection.total_changes
            self.assertEqual(_check(connection, "rollback-plan"), 0)
            for operation in ("plan", "online", "rollback", "upgrade"):
                self.assertEqual(_check(connection, operation), 2)
            self.assertEqual(connection.connection.total_changes, before)
            MigrationRecorder(connection).record_applied("botcore", "unknown")
            self.assertEqual(_check(connection, "rollback-plan"), 2)

    @override_settings(CONFIG_ENCRYPTION_KEY="synthetic-test-key")
    def test_uncleared_preview_blocks_old_worker_until_cleared(self):
        binding = BarkBinding.objects.create(
            bot=TelegramBot.objects.create(name="测试", telegram_id=9001), telegram_bot_id=9001,
            user=TelegramUser.objects.create(telegram_id=9002), device_key="synthetic",
        )
        notice = BarkPersonalNotice.objects.create(
            binding=binding, version=binding.version, message_id=1, private_preview="synthetic-encrypted-preview",
        )
        self.assertTrue(can_keep_expansion(connection, {SINGLE}))
        self.assertFalse(can_keep_expansion(connection, set(EXTENSIONS)))
        BarkPersonalNotice.objects.filter(pk=notice.pk).update(private_preview=None)
        self.assertTrue(can_keep_expansion(connection, set(EXTENSIONS)))

    @override_settings(CONFIG_ENCRYPTION_KEY="synthetic-test-key")
    def test_deleted_preview_record_cannot_hide_untracked_column_from_old_graph(self):
        binding = BarkBinding.objects.create(
            bot=TelegramBot.objects.create(name="测试", telegram_id=9001), telegram_bot_id=9001,
            user=TelegramUser.objects.create(telegram_id=9002), device_key="synthetic",
        )
        BarkPersonalNotice.objects.create(
            binding=binding, version=binding.version, message_id=1, private_preview="synthetic-encrypted-preview",
        )
        MigrationRecorder(connection).record_unapplied(*SINGLE)
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE botcore_telegrambroadcast DROP COLUMN private_user_id")
        MigrationRecorder(connection).record_unapplied(*PREVIEW)
        for first in (0, 1):
            with self.subTest(first=first), old_graph(EXTENSIONS[first:]):
                self.assertEqual(_check(connection, "rollback-plan"), 2)
        self.assertFalse(can_keep_expansion(connection, {RELAY_INDEX}))

    def test_preview_downgrade_requires_exact_ledger_and_column(self):
        self.assertTrue(can_keep_expansion(connection, {PREVIEW, SINGLE}))
        self.assertTrue(can_keep_expansion(connection, set(EXTENSIONS)))
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE botcore_barkpersonalnotice DROP COLUMN private_preview")
            self.assertFalse(can_keep_expansion(connection, {PREVIEW, SINGLE}))
            cursor.execute("ALTER TABLE botcore_barkpersonalnotice ADD COLUMN private_preview TEXT DEFAULT 'x'")
            self.assertFalse(can_keep_expansion(connection, {PREVIEW, SINGLE}))

    @override_settings(CONFIG_ENCRYPTION_KEY="synthetic-test-key")
    def test_cannot_carry_a_detailed_preselection_through_an_old_listener_cycle(self):
        binding = BarkBinding.objects.create(
            bot=TelegramBot.objects.create(name="测试", telegram_id=9001), telegram_bot_id=9001,
            user=TelegramUser.objects.create(telegram_id=9002), device_key="synthetic",
        )
        preference = NoticePreference.objects.create(**content_owner(binding))
        apply_content_change(binding, preference, "full", confirmed=False)
        self.assertTrue(can_keep_expansion(connection, {PREVIEW, SINGLE}))
        apply_content_change(binding, preference, "full", confirmed=True)
        self.assertFalse(can_keep_expansion(connection, {PREVIEW, SINGLE}))
        apply_content_change(binding, preference, "private", confirmed=True)
        self.assertTrue(can_keep_expansion(connection, {PREVIEW, SINGLE}))

    def test_duplicate_preview_record_blocks_rollback(self):
        MigrationRecorder(connection).record_applied(*PREVIEW)
        self.assertFalse(can_keep_expansion(connection, set(EXTENSIONS)))

    def test_missing_parent_blocks_retained_index(self):
        MigrationRecorder(connection).record_unapplied("botcore", "0054_bark_setup_draft_activation")
        self.assertFalse(can_keep_expansion(connection, set(EXTENSIONS)))

    def test_duplicate_expansion_is_not_accepted_by_the_old_graph(self):
        MigrationRecorder(connection).record_applied(*RELAY_INDEX)
        self.assertFalse(can_keep_expansion(connection, set(EXTENSIONS)))

    def test_rejects_missing_wrong_or_unique_index(self):
        with connection.cursor() as cursor:
            for statement in (
                'CREATE INDEX "support_relay_due_idx" ON "botcore_privatesupporttask" ("next_attempt_at", "status")',
                'CREATE UNIQUE INDEX "support_relay_due_idx" ON "botcore_privatesupporttask" ("status", "next_attempt_at")',
            ):
                cursor.execute("DROP INDEX support_relay_due_idx")
                self.assertFalse(can_keep_expansion(connection, set(EXTENSIONS)))
                cursor.execute(statement)
                self.assertFalse(can_keep_expansion(connection, set(EXTENSIONS)))
