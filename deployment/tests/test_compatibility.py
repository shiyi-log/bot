"""验证回退只保留结构一致的客服索引与可安全停用的个人预览。"""

from unittest import skipUnless
from unittest.mock import patch

from bot_deploy.compatibility import can_keep_expansion
from bot_deploy.migrations import _check
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.test import TestCase, override_settings

from botcore.models import BarkBinding, BarkPersonalNotice, TelegramBot, TelegramUser
from botcore.private_notices.models import NoticePreference
from botcore.services.bark_content import apply_content_change, content_owner

RELAY_INDEX = ("botcore", "0055_add_support_relay_index")
PREVIEW = ("botcore", "0056_bark_personal_preview")


@skipUnless(connection.vendor == "sqlite", "托管部署只支持 SQLite。")
class RetainedExpansionTests(TestCase):
    def test_only_rollback_plan_recognizes_retained_expansion(self):
        load = MigrationLoader.load_disk

        def old_graph(loader):
            load(loader)
            loader.disk_migrations.pop(PREVIEW)
            loader.disk_migrations.pop(RELAY_INDEX)

        with patch.object(MigrationLoader, "load_disk", old_graph):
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
        self.assertFalse(can_keep_expansion(connection, {RELAY_INDEX, PREVIEW}))
        BarkPersonalNotice.objects.filter(pk=notice.pk).update(private_preview=None)
        self.assertTrue(can_keep_expansion(connection, {RELAY_INDEX, PREVIEW}))

    @override_settings(CONFIG_ENCRYPTION_KEY="synthetic-test-key")
    def test_deleted_preview_record_cannot_hide_untracked_column_from_old_graph(self):
        binding = BarkBinding.objects.create(
            bot=TelegramBot.objects.create(name="测试", telegram_id=9001), telegram_bot_id=9001,
            user=TelegramUser.objects.create(telegram_id=9002), device_key="synthetic",
        )
        BarkPersonalNotice.objects.create(
            binding=binding, version=binding.version, message_id=1, private_preview="synthetic-encrypted-preview",
        )
        MigrationRecorder(connection).record_unapplied(*PREVIEW)
        load = MigrationLoader.load_disk

        def old_graph(loader):
            load(loader)
            loader.disk_migrations.pop(PREVIEW)
            if missing_index:
                loader.disk_migrations.pop(RELAY_INDEX)

        for missing_index in (True, False):
            with self.subTest(missing_index=missing_index), patch.object(MigrationLoader, "load_disk", old_graph):
                self.assertEqual(_check(connection, "rollback-plan"), 2)
        self.assertFalse(can_keep_expansion(connection, {RELAY_INDEX}))

    def test_preview_downgrade_requires_exact_ledger_and_column(self):
        self.assertTrue(can_keep_expansion(connection, {PREVIEW}))
        self.assertTrue(can_keep_expansion(connection, {RELAY_INDEX, PREVIEW}))
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE botcore_barkpersonalnotice DROP COLUMN private_preview")
            self.assertFalse(can_keep_expansion(connection, {PREVIEW}))
            cursor.execute("ALTER TABLE botcore_barkpersonalnotice ADD COLUMN private_preview TEXT DEFAULT 'x'")
            self.assertFalse(can_keep_expansion(connection, {PREVIEW}))

    @override_settings(CONFIG_ENCRYPTION_KEY="synthetic-test-key")
    def test_cannot_carry_a_detailed_preselection_through_an_old_listener_cycle(self):
        binding = BarkBinding.objects.create(
            bot=TelegramBot.objects.create(name="测试", telegram_id=9001), telegram_bot_id=9001,
            user=TelegramUser.objects.create(telegram_id=9002), device_key="synthetic",
        )
        preference = NoticePreference.objects.create(**content_owner(binding))
        apply_content_change(binding, preference, "full", confirmed=False)
        self.assertTrue(can_keep_expansion(connection, {PREVIEW}))
        apply_content_change(binding, preference, "full", confirmed=True)
        self.assertFalse(can_keep_expansion(connection, {PREVIEW}))
        apply_content_change(binding, preference, "private", confirmed=True)
        self.assertTrue(can_keep_expansion(connection, {PREVIEW}))

    def test_duplicate_preview_record_blocks_rollback(self):
        MigrationRecorder(connection).record_applied(*PREVIEW)
        self.assertFalse(can_keep_expansion(connection, {RELAY_INDEX, PREVIEW}))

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
