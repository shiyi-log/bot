"""验证实时 U 价按钮的升级兼容性和回退保护。"""

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class UsdtPriceButtonMigrationTests(TransactionTestCase):
    previous = [("botcore", "0032_telegrambotuser_keyboard_digest")]
    target = [("botcore", "0033_usdt_price_button")]

    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_pending_price_replies_block_rollback_without_buttons_but_plain_replies_survive(self):
        self.addCleanup(self.restore_schema)
        apps = MigrationExecutor(connection).migrate(self.target).apps
        bot = apps.get_model("botcore", "TelegramBot").objects.create(name="命令机器人")
        receipts = apps.get_model("botcore", "TelegramUpdateReceipt").objects
        receipts.create(bot=bot, update_id=1)
        plain = {"chat_id": 42, "text": "普通回复", "reply_markup": None}
        receipt = receipts.create(bot=bot, update_id=2, pending_replies=[plain])

        for field, value in (("price_request", {"direction": "buy"}), ("edit_message_id", 123)):
            with self.subTest(field=field):
                pending = [plain, {**plain, field: value}]
                receipts.filter(pk=receipt.pk).update(pending_replies=pending)
                with self.assertRaisesRegex(IrreversibleError, "待发.*新版"):
                    MigrationExecutor(connection).migrate(self.previous)
                receipt.refresh_from_db()
                self.assertEqual(receipt.pending_replies, pending)

        receipts.filter(pk=receipt.pk).update(pending_replies=[plain])
        MigrationExecutor(connection).migrate(self.previous)
        receipt.refresh_from_db()
        self.assertEqual(receipt.pending_replies, [plain])

    def test_upgrade_preserves_buttons_and_rollback_requires_removing_all_price_modules(self):
        self.addCleanup(self.restore_schema)
        old = MigrationExecutor(connection).migrate(self.previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="原机器人")
        legacy = old.get_model("botcore", "TelegramBotButton").objects
        legacy.create(bot=bot, text="原菜单", module="profile", callback_text="个人资料", row=2)
        legacy.create(bot=bot, text="帮助", url="https://example.com/help", placement="keyboard")
        original = list(legacy.order_by("pk").values())

        new = MigrationExecutor(connection).migrate(self.target).apps
        button = new.get_model("botcore", "TelegramBotButton")
        self.assertEqual(dict(button._meta.get_field("module").choices)["usdt_price"], "实时 U 价")
        self.assertEqual(list(button.objects.order_by("pk").values()), original)

        for enabled, placement in ((True, "inline"), (False, "keyboard")):
            with self.subTest(enabled=enabled, placement=placement):
                quote = button.objects.create(
                    bot_id=bot.pk, text="实时 U 价", module="usdt_price",
                    placement=placement, enabled=enabled, position=2,
                )
                with self.assertRaisesRegex(IrreversibleError, "实时 U 价"):
                    MigrationExecutor(connection).migrate(self.previous)
                quote.refresh_from_db()
                self.assertEqual((quote.module, quote.enabled), ("usdt_price", enabled))
                quote.delete()

        MigrationExecutor(connection).migrate(self.previous)
        self.assertEqual(list(legacy.order_by("pk").values()), original)
