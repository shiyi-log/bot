"""Django 管理站沿用模块开关，保留系统账号和用户组入口。"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import DatabaseError, connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from botcore.models import ModuleSwitch, TelegramBot


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
class ModuleAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("module-admin")
        cls.bot = TelegramBot.objects.create(name="测试机器人")

    def setUp(self):
        self.client.force_login(self.admin)

    def disable(self, *keys):
        ModuleSwitch.objects.bulk_create([ModuleSwitch(key=key, enabled=False) for key in keys])

    def test_hidden_admin_models_reject_direct_and_bulk_actions_without_locking_out_superuser(self):
        self.disable("directory", "telegram", "tron", "commerce", "settings")
        with CaptureQueriesContext(connection) as queries:
            index = self.client.get(reverse("admin:index"))
        self.assertEqual(sum(ModuleSwitch._meta.db_table in query["sql"] for query in queries), 1)
        for model in (
            "telegrambot", "telegrambotbutton", "telegramuser", "telegrambotuser", "telegramgroup",
            "telegramgroupmember", "botsettings",
        ):
            with self.subTest(model=model):
                url = reverse(f"admin:botcore_{model}_changelist")
                self.assertContains(index, url)
                self.assertEqual(self.client.get(url).status_code, 200)
        for model in (
            "tronaddress", "tronblockcursor", "tronalert",
            "trontransferevent", "shopproduct", "shopaccount", "shoporder", "shopledgerentry",
        ):
            with self.subTest(model=model):
                url = reverse(f"admin:botcore_{model}_changelist")
                self.assertNotContains(index, url)
                self.assertEqual(self.client.get(url).status_code, 403)
        for model in ("user", "group"):
            url = reverse(f"admin:auth_{model}_changelist")
            self.assertContains(index, url)
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.get("/api/modules/").status_code, 200)
        delete = reverse("admin:botcore_telegrambot_delete", args=[self.bot.pk])
        self.assertEqual(self.client.get(delete).status_code, 200)
        self.assertTrue(TelegramBot.objects.filter(pk=self.bot.pk).exists())
        self.assertEqual(self.client.post(reverse("admin:botcore_shopproduct_add"), {}).status_code, 403)
        with patch("botcore.commerce.admin.mark_order_delivered") as deliver:
            response = self.client.post(reverse("admin:botcore_shoporder_changelist"), {
                "action": "mark_delivered", "_selected_action": 1,
            })
            self.assertEqual(response.status_code, 403)
            deliver.assert_not_called()

    def test_child_modules_hide_fields_and_reject_old_forms_until_reopened(self):
        self.disable("buttons", "welcome", "clone", "orders")
        change = reverse("admin:botcore_telegrambot_change", args=[self.bot.pk])
        page = self.client.get(change)
        for field in ("welcome_enabled", "welcome_message", "clone_enabled"):
            self.assertNotContains(page, f'name="{field}"')
        for field in ("inline_buttons_visible", "reply_keyboard_visible"):
            self.assertContains(page, f'name="{field}"')
        self.assertEqual(self.client.post(change, {"name": "拒绝", "welcome_message": "拒绝"}).status_code, 403)
        self.bot.refresh_from_db()
        self.assertEqual(self.bot.name, "测试机器人")
        self.assertEqual(self.client.get(reverse("admin:botcore_shoporder_changelist")).status_code, 403)
        self.assertEqual(self.client.get(reverse("admin:botcore_shopproduct_changelist")).status_code, 200)
        ModuleSwitch.objects.filter(key="welcome").update(enabled=True)
        self.assertContains(self.client.get(change), 'name="welcome_message"')

    def test_switch_storage_fault_keeps_auth_admin_available(self):
        with patch("botcore.api.module_middleware.disabled_modules", side_effect=DatabaseError):
            self.assertEqual(self.client.get(reverse("admin:auth_user_changelist")).status_code, 200)
            self.assertEqual(self.client.get(reverse("admin:botcore_telegrambot_changelist")).status_code, 403)
