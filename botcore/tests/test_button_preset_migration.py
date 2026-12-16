"""核对自定义预设迁移对已有按钮、旧进程及回退的影响。"""

from django.db import IntegrityError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext


class ButtonPresetMigrationTests(TransactionTestCase):
    previous = [("botcore", "0044_order_handling")]
    current = [("botcore", "0045_button_presets")]

    @staticmethod
    def restore_schema():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_upgrade_and_round_trip_preserve_existing_buttons_and_legacy_writes(self):
        self.addCleanup(self.restore_schema)
        old = MigrationExecutor(connection).migrate(self.previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="已有菜单")
        buttons = old.get_model("botcore", "TelegramBotButton").objects
        menu = buttons.create(
            bot=bot, module="tron_monitor", text="监听", placement="keyboard", callback_text="请选择",
            submenu={"price_888.rate": {"text": "美元汇率", "row": 1, "position": 2, "enabled": False}},
        )
        buttons.create(bot=bot, parent=menu, text="使用说明", url="https://example.org/help")
        before = list(buttons.order_by("pk").values())
        new = MigrationExecutor(connection).migrate(self.current).apps
        self.assertEqual(MigrationExecutor(connection).migration_plan(self.current), [])
        self.assertFalse(new.get_model("botcore", "TelegramBotButtonPreset").objects.exists())
        self.assertEqual(list(buttons.order_by("pk").values()), before)

        # 旧进程在升级后仍可能按 0044 的字段写入。
        buttons.create(bot=bot, parent=menu, module="menu", text="更多", position=2)
        after = list(buttons.order_by("pk").values())
        current = new.get_model("botcore", "TelegramBotButton").objects.order_by("pk")
        self.assertEqual(list(current.values()), [dict(row, preset_id=None) for row in after])
        for target in (self.previous, self.current):
            MigrationExecutor(connection).migrate(target)
            self.assertEqual(list(buttons.order_by("pk").values()), after)

    def test_saved_presets_and_disabled_placements_block_rollback_before_schema_changes(self):
        self.addCleanup(self.restore_schema)
        apps = MigrationExecutor(connection).migrate(self.current).apps
        bot = apps.get_model("botcore", "TelegramBot").objects.create(name="预设测试")
        presets = apps.get_model("botcore", "TelegramBotButtonPreset").objects
        buttons = apps.get_model("botcore", "TelegramBotButton").objects
        preset = presets.create(bot=bot, text="帮助", callback_text="使用说明", url="https://example.org/help")
        with self.assertRaises(IntegrityError), transaction.atomic():
            presets.create(bot=bot, text=preset.text)
        for module, source in (("preset", None), ("menu", preset)):
            with self.subTest(module=module), self.assertRaises(IntegrityError), transaction.atomic():
                buttons.create(bot=bot, module=module, preset=source, text="无效配置")

        for placed in (False, True):
            if placed:
                buttons.create(bot=bot, module="preset", preset=preset, text="帮助中心", enabled=False)
            before = (list(presets.values()), list(buttons.values()))
            with self.subTest(placed=placed), CaptureQueriesContext(connection) as queries, self.assertRaises(
                IrreversibleError,
            ):
                MigrationExecutor(connection).migrate(self.previous)
            for query in queries:
                self.assertNotRegex(query["sql"], r"(?i)^\s*(ALTER|DROP|CREATE|RENAME)\b")
            self.assertEqual((list(presets.values()), list(buttons.values())), before)

        buttons.all().delete()
        presets.all().delete()
        MigrationExecutor(connection).migrate(self.previous)
        self.assertEqual(MigrationExecutor(connection).migration_plan(self.previous), [])
