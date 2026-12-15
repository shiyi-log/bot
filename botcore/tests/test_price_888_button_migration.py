"""用历史模型核对 +888 预设升级、回退和原有配置。"""

from datetime import timedelta

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone


class Price888ButtonMigrationTests(TransactionTestCase):
    previous = [("botcore", "0042_price_888_watch")]
    current = [("botcore", "0043_price_888_button_presets")]

    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_round_trip_keeps_existing_888_layout_and_active_subscription_draft(self):
        self.addCleanup(self.restore_schema)
        old = MigrationExecutor(connection).migrate(self.previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="已有菜单")
        buttons = old.get_model("botcore", "TelegramBotButton").objects
        menu = buttons.create(
            bot=bot, module="tron_monitor", text="监控",
            submenu={"price_888": {"text": "已有名称", "row": 3, "position": 3, "enabled": True}},
        )
        buttons.create(bot=bot, parent=menu, module="tron_price_888", text="号码价格")
        drafts = old.get_model("botcore", "TronSubscriptionDraft").objects
        drafts.create(
            bot=bot, telegram_bot_id=100, telegram_user_id=101, button=menu,
            action="price_888", metric="0TON", expires_at=timezone.now() + timedelta(minutes=5),
        )
        layouts = list(buttons.order_by("pk").values())
        inputs = list(drafts.values())
        new = MigrationExecutor(connection).migrate(self.current).apps
        self.assertEqual(MigrationExecutor(connection).migration_plan(self.current), [])
        self.assertEqual(list(new.get_model("botcore", "TelegramBotButton").objects.order_by("pk").values()), layouts)
        self.assertEqual(list(new.get_model("botcore", "TronSubscriptionDraft").objects.values()), inputs)
        MigrationExecutor(connection).migrate(self.previous)
        self.assertEqual(list(buttons.order_by("pk").values()), layouts)
        self.assertEqual(list(drafts.values()), inputs)

    def test_new_shortcuts_overrides_and_live_drafts_block_rollback(self):
        self.addCleanup(self.restore_schema)
        apps = MigrationExecutor(connection).migrate(self.current).apps
        bot = apps.get_model("botcore", "TelegramBot").objects.create(name="停用副本")
        buttons = apps.get_model("botcore", "TelegramBotButton").objects
        button = buttons.create(bot=bot, module="price_888_mine", text="订阅", enabled=False)
        with self.assertRaisesRegex(IrreversibleError, "直达按钮"):
            MigrationExecutor(connection).migrate(self.previous)
        item = {"text": "停用项", "row": 1, "position": 1, "enabled": False}
        for module, key in (("tron_price_888", "floor"), ("tron_monitor", "price_888.floor")):
            buttons.update(module=module, submenu={key: item})
            with self.assertRaisesRegex(IrreversibleError, "预设按钮"):
                MigrationExecutor(connection).migrate(self.previous)
            self.assertEqual(buttons.get().submenu, {key: item})
        buttons.update(submenu={})
        drafts = apps.get_model("botcore", "TronSubscriptionDraft").objects
        drafts.create(
            bot=bot, telegram_bot_id=101, telegram_user_id=202, button=button,
            button_module="price_888_mine", action="price_888", metric="1USD",
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        with self.assertRaisesRegex(IrreversibleError, "草稿过期"):
            MigrationExecutor(connection).migrate(self.previous)
        drafts.update(expires_at=timezone.now() - timedelta(seconds=5))
        MigrationExecutor(connection).migrate(self.previous)
        self.assertEqual(buttons.get().module, "tron_monitor")
