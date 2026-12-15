"""用历史模型验证 +888 监控升级、回退保护和输入来源约束。"""

from datetime import timedelta

from django.db import IntegrityError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone


class Price888MigrationTests(TransactionTestCase):
    previous = [("botcore", "0041_monitor_button_shortcuts")]
    target = [("botcore", "0042_price_888_watch")]

    def setUp(self):
        self.addCleanup(self.restore_schema)

    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_upgrade_preserves_buttons_and_drafts_and_rollback_only_cleans_expired_price_inputs(self):
        old = MigrationExecutor(connection).migrate(self.previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="原机器人", telegram_id=101)
        buttons = old.get_model("botcore", "TelegramBotButton").objects
        menu = buttons.create(
            bot=bot, text="地址监控", module="tron_monitor",
            submenu={"price_888": {"text": "地板价", "row": 2, "position": 1, "enabled": True}},
        )
        shortcut = buttons.create(
            bot=bot, text="888价格监听", module="tron_price_888", placement="keyboard", callback_text="{content}",
        )
        drafts = old.get_model("botcore", "TronSubscriptionDraft").objects
        future = timezone.now() + timedelta(minutes=10)
        past = timezone.now() - timedelta(minutes=1)
        for user_id, expiry in ((201, future), (202, past)):
            drafts.create(
                bot=bot, telegram_bot_id=101, telegram_user_id=user_id,
                button=menu, action="resource", expires_at=expiry,
            )
        original_buttons = list(buttons.order_by("pk").values())
        original_drafts = list(drafts.order_by("pk").values())

        new = MigrationExecutor(connection).migrate(self.target).apps
        self.assertEqual(MigrationExecutor(connection).migration_plan(self.target), [])
        self.assertFalse(new.get_model("botcore", "Price888Watch").objects.exists())
        current_buttons = new.get_model("botcore", "TelegramBotButton").objects
        current_drafts = new.get_model("botcore", "TronSubscriptionDraft").objects
        self.assertEqual(list(current_buttons.order_by("pk").values()), original_buttons)
        self.assertEqual(list(current_drafts.order_by("pk").values()), original_drafts)

        fields = dict(bot_id=bot.pk, telegram_bot_id=101, telegram_user_id=203, expires_at=future)
        for action, module in (("resource", ""), ("price_888", "tron_price_888")):
            with self.subTest(action=action, module=module), self.assertRaises(IntegrityError), transaction.atomic():
                current_drafts.create(**fields, action=action, button_module=module)
        current_drafts.create(**fields, button_module="", action="price_888", metric="0TON")
        current_drafts.create(
            bot_id=bot.pk, telegram_bot_id=101, telegram_user_id=204, expires_at=past,
            button_id=shortcut.pk, button_module="tron_price_888", action="price_888", metric="1USD",
        )
        with self.assertRaisesRegex(IrreversibleError, "阈值输入"):
            MigrationExecutor(connection).migrate(self.previous)
        self.assertEqual(current_drafts.filter(action="price_888").count(), 2)
        current_drafts.filter(action="price_888").update(expires_at=past)
        MigrationExecutor(connection).migrate(self.previous)
        self.assertEqual(list(buttons.order_by("pk").values()), original_buttons)
        self.assertEqual(list(drafts.order_by("pk").values()), original_drafts)
        with self.assertRaises(IntegrityError), transaction.atomic():
            drafts.create(**fields, button_module="", action="price_888")

    def test_watch_constraints_and_rollback_protection_include_paused_subscriptions(self):
        new = MigrationExecutor(connection).migrate(self.target).apps
        bot = new.get_model("botcore", "TelegramBot").objects.create(name="监控机器人", telegram_id=101)
        user = new.get_model("botcore", "TelegramUser").objects.create(telegram_id=9000000001)
        watches = new.get_model("botcore", "Price888Watch").objects
        fields = dict(bot=bot, telegram_bot_id=101, user=user, currency="TON", threshold="4200.01")
        for invalid in ({"threshold": 0}, {"currency": "CNY"}, {"telegram_bot_id": 0}):
            with self.subTest(invalid=invalid), self.assertRaises(IntegrityError), transaction.atomic():
                watches.create(**{**fields, **invalid})
        for currency in ("TON", "USD"):
            for no_four in (False, True):
                watches.create(**{**fields, "currency": currency, "no_four": no_four})
        with self.assertRaises(IntegrityError), transaction.atomic():
            watches.create(**fields)
        for enabled in (True, False):
            watches.update(enabled=enabled)
            with self.assertRaisesRegex(IrreversibleError, "监控"):
                MigrationExecutor(connection).migrate(self.previous)
            self.assertEqual(watches.filter(enabled=enabled).count(), 4)

    def test_pending_price_request_blocks_rollback_without_watches_but_plain_replies_survive(self):
        new = MigrationExecutor(connection).migrate(self.target).apps
        bot = new.get_model("botcore", "TelegramBot").objects.create(name="报价机器人")
        receipts = new.get_model("botcore", "TelegramUpdateReceipt").objects
        receipts.create(bot=bot, update_id=1)
        plain = {"chat_id": 201, "text": "普通回复", "reply_markup": None}
        pending = [plain, {**plain, "text": "", "price_888_request": "no4"}]
        receipt = receipts.create(bot=bot, update_id=2, pending_replies=pending)
        with self.assertRaisesRegex(IrreversibleError, "待发报价"):
            MigrationExecutor(connection).migrate(self.previous)
        receipt.refresh_from_db()
        self.assertEqual(receipt.pending_replies, pending)
        receipts.filter(pk=receipt.pk).update(pending_replies=[plain])
        MigrationExecutor(connection).migrate(self.previous)
        receipt.refresh_from_db()
        self.assertEqual(receipt.pending_replies, [plain])
