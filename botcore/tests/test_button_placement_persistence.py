"""验证两种按钮的保存、复制、并发写入和旧库迁移。"""

from django.core.exceptions import ValidationError as ModelValidationError
from django.db import connection, models
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from botcore.api.bot.serializers import TelegramBotButtonConflict, TelegramBotButtonSerializer
from botcore.models import TelegramBot, TelegramBotButton


class ButtonPlacementPersistenceTests(TestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="菜单机器人")
        self.client = APIClient()
        self.button_fields = {"bot": self.bot.pk, "text": "帮助", "url": "https://example.com/help"}

    def post_button(self, **fields):
        return self.client.post("/api/bot-buttons/", {**self.button_fields, **fields}, format="json")

    def test_legacy_default_and_keyboard_can_use_the_same_slot(self):
        inline = self.post_button()
        keyboard = self.post_button(placement="keyboard")
        self.assertEqual(inline.status_code, 201)
        self.assertEqual(keyboard.status_code, 201)
        self.assertEqual(inline.data["placement"], "inline")
        self.assertEqual(inline.data["placement_label"], "消息按钮")
        self.assertEqual(keyboard.data["placement"], "keyboard")
        self.assertEqual(keyboard.data["placement_label"], "底部键盘")
        self.assertEqual((inline.data["row"], inline.data["position"]), (1, 1))
        self.assertEqual((keyboard.data["row"], keyboard.data["position"]), (1, 1))

        filtered = self.client.get("/api/bot-buttons/", {"bot": self.bot.pk, "placement": "keyboard"})
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual([row["id"] for row in filtered.data["results"]], [keyboard.data["id"]])

        path = f"/api/bot-buttons/{keyboard.data['id']}/"
        updated = self.client.patch(path, {"enabled": False}, format="json")
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.data["placement"], "keyboard")
        self.assertFalse(updated.data["enabled"])

        invalid = self.client.patch(path, {"placement": "inline"}, format="json")
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("position", invalid.data)

        legacy = self.client.put(path, self.button_fields, format="json")
        self.assertEqual(legacy.status_code, 200)
        self.assertEqual(legacy.data["placement"], "keyboard")
        self.assertEqual(self.post_button(placement="other").status_code, 400)

    def test_keyboard_labels_are_trimmed_unique_per_bot_and_reserve_commands(self):
        keyboard = self.post_button(placement="keyboard", text="  Help  ")
        self.assertEqual(keyboard.status_code, 201)
        self.assertEqual(keyboard.data["text"], "Help")
        duplicate = self.post_button(placement="keyboard", text="Help", position=2)
        self.assertEqual(duplicate.status_code, 400)
        self.assertIn("text", duplicate.data)
        other_case = self.post_button(placement="keyboard", text="help", position=2)
        self.assertEqual(other_case.status_code, 201)
        other_bot = TelegramBot.objects.create(name="另一个机器人")
        self.assertEqual(self.post_button(placement="keyboard", text="Help", bot=other_bot.pk).status_code, 201)

        self.assertEqual(self.post_button(text="/start").status_code, 201)
        reserved = self.client.patch(
            f"/api/bot-buttons/{keyboard.data['id']}/", {"text": "  /start"}, format="json",
        )
        self.assertEqual(reserved.status_code, 400)
        self.assertIn("text", reserved.data)
        button = TelegramBotButton(bot=self.bot, placement="keyboard", text=" /start", module="welcome", position=3)
        with self.assertRaises(ModelValidationError) as caught:
            button.full_clean()
        self.assertIn("text", caught.exception.message_dict)

    def test_disabled_keyboard_can_reuse_text_until_enabled(self):
        enabled = self.post_button(placement="keyboard")
        disabled = self.post_button(placement="keyboard", enabled=False, position=2)
        self.assertEqual((enabled.status_code, disabled.status_code), (201, 201))
        path = f"/api/bot-buttons/{disabled.data['id']}/"
        conflict = self.client.patch(path, {"enabled": True}, format="json")
        self.assertEqual(conflict.status_code, 400)
        self.assertIn("text", conflict.data)

        self.assertEqual(self.client.delete(f"/api/bot-buttons/{enabled.data['id']}/").status_code, 204)
        self.assertEqual(self.client.patch(path, {"enabled": True}, format="json").status_code, 200)

    def test_concurrent_layout_conflict_returns_the_matching_field_error(self):
        for conflicting_fields, field in (
            ({"text": "其他按钮"}, "position"),
            ({"position": 2}, "text"),
        ):
            with self.subTest(field=field):
                self.bot.buttons.all().delete()
                serializer = TelegramBotButtonSerializer(data={**self.button_fields, "placement": "keyboard"})
                self.assertTrue(serializer.is_valid(), serializer.errors)
                self.assertEqual(self.post_button(placement="keyboard", **conflicting_fields).status_code, 201)
                with self.assertRaises(ValidationError) as caught:
                    serializer.save()
                self.assertIn(field, caught.exception.detail)
                self.assertEqual(self.bot.buttons.count(), 1)

    def test_concurrent_edits_do_not_overwrite_the_saved_configuration(self):
        original = self.post_button(placement="keyboard")
        button = TelegramBotButton.objects.get(pk=original.data["id"])
        stale = TelegramBotButtonSerializer(button, data={"row": 2}, partial=True)
        self.assertTrue(stale.is_valid(), stale.errors)
        path = f"/api/bot-buttons/{button.pk}/"
        updated = self.client.patch(path, {"text": "地址查询"}, format="json")
        self.assertEqual(updated.status_code, 200)
        with self.assertRaises(TelegramBotButtonConflict):
            stale.save()
        button.refresh_from_db()
        self.assertEqual((button.text, button.row, button.placement), ("地址查询", 1, "keyboard"))

    def test_button_text_patch_is_scoped_to_the_selected_bot(self):
        button = self.bot.buttons.create(
            text="旧文案", module="tron_monitor", placement="keyboard", row=2, position=3, enabled=False,
        )
        path = f"/api/bot-buttons/{button.pk}/?bot={self.bot.pk}"
        updated = self.client.patch(path, {"text": "  新文案  "}, format="json")
        self.assertEqual(updated.status_code, 200)
        button.refresh_from_db()
        self.assertEqual(button.text, "新文案")
        self.assertEqual(
            (button.bot_id, button.module, button.placement, button.row, button.position, button.enabled),
            (self.bot.pk, "tron_monitor", "keyboard", 2, 3, False),
        )

        button.bot = TelegramBot.objects.create(name="另一个机器人")
        button.save(update_fields=["bot", "updated_at"])
        stale = self.client.patch(path, {"text": "过期编辑"}, format="json")
        self.assertEqual(stale.status_code, 404)
        button.refresh_from_db()
        self.assertEqual(button.text, "新文案")

    def test_clone_preserves_each_placement_and_destination(self):
        self.assertEqual(self.post_button().status_code, 201)
        self.assertEqual(self.post_button(placement="keyboard", module="welcome", url="").status_code, 201)
        response = self.client.post(f"/api/bots/{self.bot.pk}/clone/", {}, format="json")
        self.assertEqual(response.status_code, 201)
        clone = TelegramBot.objects.get(pk=response.data["id"])
        self.assertEqual(
            list(clone.buttons.values_list("placement", "url", "module", "row", "position")),
            [("inline", self.button_fields["url"], "", 1, 1), ("keyboard", "", "welcome", 1, 1)],
        )


class ButtonPlacementMigrationTests(TransactionTestCase):
    previous = [("botcore", "0019_private_support")]
    target = [("botcore", "0020_telegrambot_button_placement")]

    @staticmethod
    def restore_latest_schema():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_upgrade_preserves_existing_buttons_and_blocks_unsafe_rollback(self):
        self.addCleanup(self.restore_latest_schema)
        old_apps = MigrationExecutor(connection).migrate(self.previous).apps
        old_buttons = old_apps.get_model("botcore", "TelegramBotButton").objects
        bot = old_apps.get_model("botcore", "TelegramBot").objects.create(name="旧版机器人")
        link = old_buttons.create(bot=bot, text="帮助", url="https://example.com/help", enabled=False)
        module = old_buttons.create(bot=bot, text="欢迎", module="welcome", position=2)

        new_apps = MigrationExecutor(connection).migrate(self.target).apps
        new_buttons = new_apps.get_model("botcore", "TelegramBotButton").objects
        self.assertEqual(
            list(new_buttons.filter(bot_id=bot.pk).values_list("id", "placement", "url", "module", "enabled")),
            [(link.pk, "inline", link.url, "", False), (module.pk, "inline", "", "welcome", True)],
        )

        keyboard = new_buttons.create(bot_id=bot.pk, placement="keyboard", text="欢迎", module="welcome")
        with self.assertRaises(IrreversibleError):
            MigrationExecutor(connection).migrate(self.previous)
        self.assertTrue(new_buttons.filter(pk=keyboard.pk, placement="keyboard").exists())

        keyboard.delete()
        MigrationExecutor(connection).migrate(self.previous)
        self.assertEqual(
            list(old_buttons.filter(bot_id=bot.pk).values_list("id", "url", "module", "enabled")),
            [(link.pk, link.url, "", False), (module.pk, "", "welcome", True)],
        )

    @skipUnlessDBFeature("supports_partial_indexes")
    def test_adopts_already_applied_keyboard_branch_without_changing_button_placement(self):
        self.addCleanup(self.restore_latest_schema)
        apps = MigrationExecutor(connection).migrate(self.target).apps
        bot_model = apps.get_model("botcore", "TelegramBot")
        button_model = apps.get_model("botcore", "TelegramBotButton")
        bot = bot_model.objects.create(name="已启用旧版键盘的机器人")
        inline = bot.buttons.create(text="文档", url="https://example.com/docs")
        keyboard = bot.buttons.create(placement="keyboard", text="地址监听", module="tron_monitor")
        recorder = MigrationRecorder(connection)
        legacy = ("botcore", "0018_telegrambot_button_placement")

        # 复原旧分支相同的字段和坐标结构，以及不同的键盘文字索引和迁移记录。
        previous_text_index = models.UniqueConstraint(
            fields=("bot", "text"),
            condition=models.Q(placement="keyboard"),
            name="unique_telegram_bot_keyboard_text",
        )
        with connection.schema_editor() as schema_editor:
            current_text_index = next(
                constraint for constraint in button_model._meta.constraints
                if constraint.name == "unique_enabled_telegram_bot_keyboard_text"
            )
            schema_editor.remove_constraint(button_model, current_text_index)
            schema_editor.add_constraint(button_model, previous_text_index)
            recorder.record_unapplied(*self.target[0])
            recorder.record_applied(*legacy)

        MigrationExecutor(connection).migrate(self.target)
        self.assertEqual(
            list(bot.buttons.values_list("id", "placement", "row", "position", "module")),
            [(inline.pk, "inline", 1, 1, ""), (keyboard.pk, "keyboard", 1, 1, "tron_monitor")],
        )
        self.assertNotIn(legacy, recorder.applied_migrations())
        self.assertIn(self.target[0], recorder.applied_migrations())
        disabled = bot.buttons.create(
            placement="keyboard", text=keyboard.text, module="tron_monitor", position=2, enabled=False,
        )
        self.assertFalse(disabled.enabled)
