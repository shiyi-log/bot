"""ID 查询预设的后台保存、机器人隔离和迁移回退。"""

from urllib.parse import urlencode

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from rest_framework.test import APITestCase

from botcore.models import TelegramBot


ID_BUTTONS = {"user_id": "查询用户 ID", "group_id": "查询群组 ID", "channel_id": "查询频道 ID"}


class IdButtonApiTests(APITestCase):
    def test_clone_preserves_both_placements_and_edits_stay_on_selected_bot(self):
        bot = TelegramBot.objects.create(name="ID 查询")
        expected = []
        for placement in ("inline", "keyboard"):
            for position, (module, text) in enumerate(ID_BUTTONS.items(), start=1):
                fields = {
                    "module": module, "text": text, "callback_text": f"{text}\n{{content}}",
                    "position": position, "placement": placement,
                }
                created = self.client.post("/api/bot-buttons/", {"bot": bot.pk, **fields}, format="json")
                self.assertEqual(created.status_code, 201)
                self.assertEqual((created.data["url"], created.data["submenu_presets"]), ("", {}))
                expected.append(fields)

        clone = self.client.post(f"/api/bots/{bot.pk}/clone/", {}, format="json")
        self.assertEqual(clone.status_code, 201)
        clone_id = clone.data["id"]
        listed = self.client.get("/api/bot-buttons/", {"bot": clone_id})
        self.assertEqual(listed.status_code, 200)
        buttons = listed.data["results"]
        self.assertEqual({item["bot"] for item in buttons}, {clone_id})
        self.assertCountEqual([{key: item[key] for key in expected[0]} for item in buttons], expected)

        selected = buttons[0]
        query = urlencode({"bot": clone_id, "expected_updated_at": selected["updated_at"]})
        path = f"/api/bot-buttons/{selected['id']}/?{query}"
        updated = self.client.patch(path, {"enabled": False}, format="json")
        self.assertEqual(updated.status_code, 200)
        self.assertFalse(updated.data["enabled"])
        self.assertEqual(self.client.patch(path, {"enabled": True}, format="json").status_code, 409)
        self.assertFalse(bot.buttons.filter(enabled=False).exists())


class IdButtonMigrationTests(TransactionTestCase):
    previous = [("botcore", "0034_automatic_recharge")]
    target = [("botcore", "0035_id_query_buttons")]

    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_upgrade_preserves_buttons_and_rollback_protects_new_modules_even_when_disabled(self):
        self.addCleanup(self.restore_schema)
        old = MigrationExecutor(connection).migrate(self.previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="已有机器人")
        legacy = old.get_model("botcore", "TelegramBotButton").objects
        legacy.create(bot=bot, text="行情", module="usdt_price", callback_text="报价\n{content}")
        original = list(legacy.values())

        new = MigrationExecutor(connection).migrate(self.target).apps
        model = new.get_model("botcore", "TelegramBotButton")
        choices = dict(model._meta.get_field("module").choices)
        self.assertEqual({module: choices[module] for module in ID_BUTTONS}, ID_BUTTONS)
        MigrationExecutor(connection).migrate(self.target)
        self.assertEqual(list(model.objects.values()), original)

        for module, text in ID_BUTTONS.items():
            with self.subTest(module=module):
                button = model.objects.create(
                    bot_id=bot.pk, text=text, module=module, placement="keyboard", enabled=False,
                )
                with self.assertRaisesRegex(IrreversibleError, "ID 查询按钮"):
                    MigrationExecutor(connection).migrate(self.previous)
                button.refresh_from_db()
                self.assertEqual((button.module, button.enabled), (module, False))
                button.delete()

        MigrationExecutor(connection).migrate(self.previous)
        self.assertEqual(list(legacy.values()), original)
