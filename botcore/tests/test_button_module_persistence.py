"""验证模块按钮配置、复制和已有链接的数据迁移。"""

from urllib.parse import urlencode

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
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
        for index, module in enumerate(TelegramBotButton.Module):
            with self.subTest(module=module):
                fields = {"preset": self.bot.button_presets.create(text=module.label).pk} if module == "preset" else {}
                response = self.post_button(module=module, row=index // 8 + 1, position=index % 8 + 1, **fields)
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.data["module"], module)
                self.assertEqual(response.data["url"], "")

        url = f"/api/bot-buttons/?bot={self.bot.pk}"
        modules = []
        while url:
            listed = self.client.get(url)
            self.assertEqual(listed.status_code, 200)
            modules.extend(item["module"] for item in listed.data["results"])
            url = listed.data["next"]
        self.assertEqual(modules, TelegramBotButton.Module.values)

    def test_callback_text_is_independent_of_the_label_and_uses_button_version(self):
        created = self.post_button(module="tron_monitor", callback_text="  请选择\n{content}  ")
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.data["callback_text"], "请选择\n{content}")
        path = f"/api/bot-buttons/{created.data['id']}/"
        version = urlencode({"bot": self.bot.pk, "expected_updated_at": created.data["updated_at"]})
        updated = self.client.patch(f"{path}?{version}", {"callback_text": "新回复"}, format="json")
        self.assertEqual(updated.status_code, 200)
        self.assertEqual((updated.data["text"], updated.data["callback_text"]), ("Menu", "新回复"))
        stale = self.client.patch(f"{path}?{version}", {"callback_text": "过期回复"}, format="json")
        self.assertEqual(stale.status_code, 409)
        renamed = self.client.patch(path, {"text": "改名"}, format="json")
        self.assertEqual(renamed.data["callback_text"], "新回复")
        listed = self.client.get("/api/bot-buttons/", {"bot": self.bot.pk})
        self.assertEqual(listed.data["results"][0]["callback_text"], "新回复")
        self.assertEqual(self.client.patch(path, {"callback_text": "  \n "}, format="json").status_code, 200)
        self.assertEqual(self.client.get(path).data["callback_text"], "")

    def test_callback_text_requires_a_bot_reply_and_is_cleared_for_inline_links(self):
        invalid = self.post_button(url=self.button_url, callback_text="不可使用")
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("callback_text", invalid.data)
        created = self.post_button(placement="keyboard", url=self.button_url, callback_text="文档\n{content}")
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.data["callback_text"], "文档\n{content}")
        path = f"/api/bot-buttons/{created.data['id']}/"
        moved = self.client.patch(path, {"placement": "inline"}, format="json")
        self.assertEqual(moved.status_code, 200)
        self.assertEqual((moved.data["url"], moved.data["callback_text"]), (self.button_url, ""))
        module = self.client.patch(path, {"url": "", "module": "profile", "callback_text": "资料"}, format="json")
        self.assertEqual(module.data["callback_text"], "资料")
        link = self.client.patch(path, {"url": self.button_url, "module": ""}, format="json")
        self.assertEqual(link.data["callback_text"], "")

    def test_callback_text_validates_utf16_and_content_placeholder_in_api_and_admin(self):
        for invalid in ("😀" * 2048 + "!", "{content}，{content}"):
            with self.subTest(length=len(invalid)):
                response = self.post_button(module="profile", callback_text=invalid)
                self.assertEqual(response.status_code, 400)
                self.assertIn("callback_text", response.data)
                button = TelegramBotButton(bot=self.bot, text="个人中心", module="profile", callback_text=invalid)
                with self.assertRaises(ValidationError) as caught:
                    button.full_clean()
                self.assertIn("callback_text", caught.exception.message_dict)
        accepted = self.post_button(module="profile", callback_text="😀" * 2048)
        self.assertEqual(accepted.status_code, 201)
        self.assertEqual(accepted.data["callback_text"], "😀" * 2048)

    def test_model_reports_invalid_callback_text_as_a_field_error(self):
        for value, destination in (
            (None, {"module": "welcome"}),
            ("\udfff", {"module": "welcome"}),
            ("链接不触发回复", {"url": self.button_url}),
        ):
            with self.subTest(value=value):
                button = TelegramBotButton(bot=self.bot, text="帮助", callback_text=value, **destination)
                with self.assertRaises(ValidationError) as caught:
                    button.full_clean()
                self.assertIn("callback_text", caught.exception.message_dict)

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
        self.bot.buttons.create(
            text="Monitor", module="tron_monitor", callback_text="请选择监听方式", enabled=False, position=2,
        )
        response = self.client.post(f"/api/bots/{self.bot.pk}/clone/", {}, format="json")
        self.assertEqual(response.status_code, 201)
        cloned = TelegramBot.objects.get(pk=response.data["id"])
        self.assertEqual(list(cloned.buttons.values_list("callback_text", flat=True)), ["", "请选择监听方式"])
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

    def test_callback_text_defaults_for_existing_and_legacy_writes_and_protects_rollback(self):
        previous = [("botcore", "0028_wallet_buttons_and_recharge_draft")]
        target = [("botcore", "0029_telegrambotbutton_callback_text")]
        self.addCleanup(self.restore_schema)
        old = MigrationExecutor(connection).migrate(previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="原机器人")
        legacy = old.get_model("botcore", "TelegramBotButton").objects
        button = legacy.create(bot=bot, text="菜单", module="tron_monitor", enabled=False)
        new = MigrationExecutor(connection).migrate(target).apps
        buttons = new.get_model("botcore", "TelegramBotButton").objects
        legacy.create(bot=bot, text="旧客户端", module="welcome", position=2)
        self.assertEqual(list(buttons.values_list("callback_text", flat=True)), ["", ""])
        buttons.filter(pk=button.pk).update(callback_text="自定义回复")
        with self.assertRaisesRegex(IrreversibleError, "备份.*清空"):
            MigrationExecutor(connection).migrate(previous)
        self.assertEqual(buttons.get(pk=button.pk).callback_text, "自定义回复")
        buttons.filter(pk=button.pk).update(callback_text="")
        MigrationExecutor(connection).migrate(previous)
        self.assertEqual(list(legacy.values_list("text", flat=True)), ["菜单", "旧客户端"])
        MigrationExecutor(connection).migrate(target)
        self.assertEqual(list(buttons.values_list("callback_text", flat=True)), ["", ""])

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
