"""验证模块按钮配置、复制和已有链接的数据迁移。"""

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from botcore.middleware.welcome import build_reply_markup
from botcore.models import TelegramBot, TelegramBotButton, TelegramModuleClone


class BotButtonModulePersistenceTests(TestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="Module bot")
        self.client = APIClient()
        self.button_url = "https://example.com/help"

    def post_button(self, **fields):
        return self.client.post(
            "/api/bot-buttons/", {"bot": self.bot.pk, "text": "Menu", **fields}, format="json",
        )

    def test_named_modules_do_not_require_a_url_and_are_read_back(self):
        for position, module in enumerate(TelegramBotButton.Module, start=1):
            with self.subTest(module=module):
                response = self.post_button(module=module, position=position)
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.data["module"], module)
                self.assertEqual(response.data["url"], "")

        listed = self.client.get("/api/bot-buttons/", {"bot": self.bot.pk})
        self.assertEqual(listed.status_code, 200)
        self.assertEqual([item["module"] for item in listed.data["results"]], TelegramBotButton.Module.values)

    def test_url_and_module_are_mutually_exclusive_during_create_and_patch(self):
        for fields, error_field in (
            ({}, "url"),
            ({"module": "unavailable"}, "module"),
            ({"module": "welcome", "url": self.button_url}, "url"),
        ):
            with self.subTest(fields=fields):
                invalid = self.post_button(**fields)
                self.assertEqual(invalid.status_code, 400)
                self.assertIn(error_field, invalid.data)

        legacy = self.post_button(url=self.button_url)
        self.assertEqual(legacy.status_code, 201)
        self.assertEqual(legacy.data["module"], "")
        path = f"/api/bot-buttons/{legacy.data['id']}/"

        conflict = self.client.patch(path, {"module": "welcome"}, format="json")
        self.assertEqual(conflict.status_code, 400)
        switched = self.client.patch(path, {"module": "welcome", "url": ""}, format="json")
        self.assertEqual(switched.status_code, 200)
        self.assertEqual(switched.data["module"], "welcome")
        self.assertEqual(switched.data["url"], "")

        unrelated = self.client.patch(path, {"enabled": False}, format="json")
        self.assertEqual(unrelated.status_code, 200)
        self.assertEqual(unrelated.data["module"], "welcome")
        missing = self.client.patch(path, {"module": ""}, format="json")
        self.assertEqual(missing.status_code, 400)
        restored = self.client.patch(path, {"module": "", "url": self.button_url}, format="json")
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(restored.data["module"], "")
        self.assertEqual(restored.data["url"], self.button_url)

    def test_model_validation_rejects_conflicting_destinations(self):
        button = TelegramBotButton(bot=self.bot, text="Both", url=self.button_url, module="welcome")
        with self.assertRaises(ValidationError) as error:
            button.full_clean()
        self.assertIn("url", error.exception.message_dict)

    def test_markup_preserves_urls_and_hides_unavailable_modules(self):
        url = self.bot.buttons.create(text="Help", url=self.button_url)
        monitor = self.bot.buttons.create(text="Monitor", module="tron_monitor", position=2)
        welcome = self.bot.buttons.create(text="Welcome", module="welcome", row=2)
        clone = self.bot.buttons.create(text="Clone", module="clone", row=2, position=2)
        self.bot.buttons.create(text="Disabled", module="welcome", row=3, enabled=False)

        url_button = {"text": url.text, "url": self.button_url}
        monitor_button = {"text": monitor.text, "callback_data": f"module:{monitor.pk}:tron_monitor"}
        self.assertEqual(build_reply_markup(self.bot), {"inline_keyboard": [
            [url_button, monitor_button],
            [
                {"text": welcome.text, "callback_data": f"module:{welcome.pk}:welcome"},
                {"text": clone.text, "callback_data": f"module:{clone.pk}:clone"},
            ],
        ]})

        self.bot.welcome_enabled = self.bot.clone_enabled = False
        self.assertEqual(build_reply_markup(self.bot), {"inline_keyboard": [[url_button, monitor_button]]})

    def test_cloned_bot_copies_both_destinations(self):
        self.bot.buttons.create(text="Help", url=self.button_url)
        self.bot.buttons.create(text="Monitor", module="tron_monitor", enabled=False, position=2)
        response = self.client.post(f"/api/bots/{self.bot.pk}/clone/", {}, format="json")
        self.assertEqual(response.status_code, 201)
        cloned = TelegramBot.objects.get(pk=response.data["id"])
        self.assertEqual(
            list(cloned.buttons.values_list("text", "url", "module", "position", "enabled")),
            [("Help", self.button_url, "", 1, True), ("Monitor", "", "tron_monitor", 2, False)],
        )

    def test_module_clone_request_is_unique_per_source_and_requester(self):
        first_clone = TelegramBot.objects.create(name="First clone")
        second_clone = TelegramBot.objects.create(name="Second clone")
        TelegramModuleClone.objects.create(source=self.bot, clone=first_clone, telegram_user_id=42)
        with self.assertRaises(IntegrityError), transaction.atomic():
            TelegramModuleClone.objects.create(source=self.bot, clone=second_clone, telegram_user_id=42)
        TelegramModuleClone.objects.create(source=self.bot, clone=second_clone, telegram_user_id=43)
        self.assertEqual(self.bot.module_clone_requests.count(), 2)


class BotButtonModuleMigrationTests(TransactionTestCase):
    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_existing_url_buttons_keep_their_destination_after_upgrade(self):
        previous = [("botcore", "0015_telegrambot_telegram_name")]
        target = [("botcore", "0016_telegrambot_button_modules")]
        self.addCleanup(self.restore_schema)
        executor = MigrationExecutor(connection)
        executor.migrate(previous)
        apps = executor.loader.project_state(previous).apps
        bot = apps.get_model("botcore", "TelegramBot").objects.create(name="Existing bot")
        button = apps.get_model("botcore", "TelegramBotButton").objects.create(
            bot=bot, text="Existing link", url="https://example.com/docs",
        )

        executor = MigrationExecutor(connection)
        executor.migrate(target)
        migrated = executor.loader.project_state(target).apps.get_model("botcore", "TelegramBotButton").objects.get(
            pk=button.pk,
        )
        self.assertEqual((migrated.url, migrated.module), ("https://example.com/docs", ""))
        self.restore_schema()
        migrated = TelegramBotButton.objects.select_related("bot").get(pk=button.pk)
        self.assertEqual(build_reply_markup(migrated.bot), {"inline_keyboard": [[
            {"text": "Existing link", "url": "https://example.com/docs"},
        ]]})
