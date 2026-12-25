"""关闭模块后覆盖各管理入口、共享查询及跨模块数据来源。"""

from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import DatabaseError, connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from botcore.api.operator_access import COMMERCE_REVIEWER_GROUP
from botcore.commerce.models import ShopAccount, ShopProduct
from botcore.models import ModuleSwitch, OperationLog, TelegramBot, TelegramBotUser, TelegramUser
from botcore.services.operation_logs import get_tron_scan_log_enabled, update_log_settings


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
class ModuleAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("module-admin")
        cls.bot = TelegramBot.objects.create(name="目录选择样例", telegram_id=111, token_env_var="HIDDEN_LABEL")

    def setUp(self):
        self.client = APIClient()
        self.client.force_login(self.admin)

    def disable(self, *keys):
        ModuleSwitch.objects.bulk_create([ModuleSwitch(key=key, enabled=False) for key in keys])

    def test_resource_detail_actions_and_explicit_routes_are_blocked_before_work(self):
        bot = self.bot.pk
        endpoints = {
            "dashboard": ["dashboard/summary/"],
            "accounts": ["telegram-accounts/", "telegram-accounts/login/start/", "telegram-accounts/1/check/"],
            "clone": [f"bots/{bot}/clone/"],
            "private_notices": ["private-notices/overview/"],
            "tron": [
                "tron/addresses/", "tron/addresses/1/check/", "tron/alerts/", "tron/events/",
                "tron/freeze-settings/", "tron/freeze-settings/broadcasts/", "tron/freeze-settings/broadcasts/1/",
            ],
            "commerce": [
                "commerce/orders/", "commerce/products/next-slot/", "commerce/products/1/",
                "commerce/subscriptions/", "commerce/order-center/", "commerce/recharge-bots/",
                "commerce/recharges/", "commerce/recharges/DEMO/review/", "commerce/recharge-bots/1/address/",
            ],
            "support": [f"private-support/bots/{bot}/settings/"],
        }
        self.disable(*endpoints)
        for routes in endpoints.values():
            for route in routes:
                with self.subTest(route=route):
                    response = self.client.get(f"/api/{route}")
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(response.json()["code"], "module_disabled")
                    self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(self.client.delete("/api/telegram-accounts/1/").status_code, 403)
        self.assertEqual(self.client.post("/api/telegram-accounts/login/start/", {}).status_code, 403)
        self.assertEqual(self.client.post("/api/tron/addresses/1/check/", {}).status_code, 403)
        self.assertTrue(TelegramBot.objects.filter(pk=bot).exists())
        self.assertTrue(self.client.get("/api/private-support/session/").json()["authenticated"])
        self.assertEqual(self.client.delete("/api/private-support/session/").status_code, 200)
        self.assertEqual(self.client.get("/api/bots/").status_code, 401)

    def test_shared_session_keeps_csrf_and_authentication_when_support_is_disabled(self):
        self.disable("support")
        client = APIClient(enforce_csrf_checks=True)
        password = "synthetic-admin-passphrase"
        self.admin.set_password(password)
        self.admin.save(update_fields=["password"])
        url = "/api/private-support/session/"
        data = {"username": self.admin.username, "password": password}
        self.assertEqual(client.post(url, data, format="json").status_code, 403)
        session = client.get(url).json()
        self.assertFalse(session["authenticated"])
        logged_in = client.post(url, data, format="json", HTTP_X_CSRFTOKEN=session["csrf_token"])
        self.assertTrue(logged_in.json()["authenticated"])
        self.assertEqual(client.get("/api/settings/").status_code, 200)
        self.assertEqual(client.get(f"/api/private-support/bots/{self.bot.pk}/settings/").status_code, 403)
        self.assertEqual(client.delete(url).status_code, 403)
        logged_out = client.delete(url, HTTP_X_CSRFTOKEN=logged_in.json()["csrf_token"])
        self.assertFalse(logged_out.json()["authenticated"])

    def test_disabled_business_route_names_the_blocked_dependency(self):
        self.disable("telegram")
        response = self.client.get(f"/api/private-support/bots/{self.bot.pk}/settings/")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["module"], "support")
        self.assertEqual(response.json()["requires"], ["telegram"])
        self.assertIn("机器人轮询与投递", response.json()["detail"])
        self.assertIn("模块管理", response.json()["detail"])

    def test_single_recipient_routes_explain_why_they_are_paused(self):
        self.disable("private_notices")
        for endpoint in ("private-recipients", "private-history", "private-preview", "private-send"):
            with self.subTest(endpoint=endpoint):
                response = self.client.get(f"/api/broadcasts/{endpoint}/")
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json()["module"], "private_messages")
                self.assertEqual(response.json()["requires"], ["private_notices"])
                self.assertIn("私聊通知", response.json()["detail"])
        self.assertEqual(self.client.get("/api/broadcasts/", {"bot": self.bot.pk}).status_code, 200)

    def test_session_snapshot_failure_cannot_report_an_empty_list_or_partially_sign_in(self):
        url = "/api/backoffice/session/"
        password = "synthetic-module-only"
        self.admin.set_password(password)
        self.admin.save(update_fields=["password"])
        self.client.force_login(self.admin)
        with patch("botcore.api.backoffice_session.disabled_modules", side_effect=DatabaseError("内部故障")):
            status = self.client.get(url)
            self.assertEqual(self.client.delete(url).status_code, 200)
            self.assertFalse(self.client.get(url).json()["authenticated"])
            sign_in = self.client.post(url, {"username": self.admin.username, "password": password}, format="json")
            for response in (status, sign_in):
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["code"], "module_unavailable")
                self.assertNotIn("disabled_modules", response.json())
                self.assertNotIn("内部故障", response.json()["detail"])
                self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(self.client.get(url).json()["authenticated"])

    def test_logout_during_module_outage_still_requires_the_current_csrf_token(self):
        url = "/api/backoffice/session/"
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.admin)
        token = client.get(url).json()["csrf_token"]
        with patch("botcore.api.backoffice_session.disabled_modules", side_effect=DatabaseError):
            response = client.get(url)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["code"], "module_unavailable")
            self.assertNotIn("csrf_token", response.json())
            self.assertEqual(client.delete(url).status_code, 403)
            self.assertEqual(client.delete(url, HTTP_X_CSRFTOKEN="invalid").status_code, 403)
        self.assertTrue(client.get(url).json()["authenticated"])
        with patch("botcore.api.backoffice_session.disabled_modules", side_effect=DatabaseError):
            signed_out = client.delete(url, HTTP_X_CSRFTOKEN=token)
            self.assertEqual(signed_out.status_code, 200)
            self.assertFalse(signed_out.json()["authenticated"])
        self.assertFalse(client.get(url).json()["authenticated"])
        self.assertEqual(client.delete(url, HTTP_X_CSRFTOKEN=token).status_code, 403)

    def test_directory_selector_stays_minimal_and_respects_separate_permissions(self):
        self.disable("telegram", "directory")
        url = f"/api/bots/{self.bot.pk}/"
        self.assertEqual(self.client.get(url).status_code, 200)
        result, = self.client.get("/api/bots/", {"directory": "1", "search": self.bot.name}).json()["results"]
        self.assertEqual(set(result), {"id", "name", "username", "telegram_id", "telegram_name"})
        self.assertEqual(self.client.get(url, {"directory": "1"}).json(), result)
        self.assertEqual(self.client.get("/api/bots/?directory=1&search=HIDDEN_LABEL").json()["count"], 0)
        with patch("botcore.api.operator_access.backoffice_user_capabilities", return_value={"bots.read"}):
            self.assertEqual(self.client.get(url, {"directory": "1"}).status_code, 403)
            self.assertEqual(self.client.patch(f"{url}?directory=1", {"name": "拒绝"}, format="json").status_code, 403)

    def test_disabled_bot_features_reject_mixed_writes_without_blocking_other_fields(self):
        before = TelegramBot.objects.count()
        self.disable("buttons", "clone", "welcome")
        url = f"/api/bots/{self.bot.pk}/"
        for field in ("clone_enabled", "welcome_enabled", "welcome_message"):
            with self.subTest(field=field):
                payload = {"name": "拒绝", field: False}
                self.assertEqual(self.client.patch(url, payload, format="json").status_code, 403)
                self.assertEqual(self.client.post("/api/bots/", payload, format="json").status_code, 403)
        self.assertEqual(self.client.post(f"{url}clone/", {}, format="json").status_code, 403)
        self.assertEqual(TelegramBot.objects.count(), before)
        self.assertEqual(TelegramBot.objects.get(pk=self.bot.pk).name, self.bot.name)
        result = self.client.patch(url, {
            "name": "允许", "reply_keyboard_visible": False, "inline_buttons_visible": False,
        }, format="json")
        self.assertEqual(result.status_code, 200)
        self.assertFalse(result.json()["reply_keyboard_visible"])
        self.assertFalse(result.json()["inline_buttons_visible"])

    def test_center_omits_disabled_sources_in_rows_counts_and_totals_and_respects_roles(self):
        user = TelegramUser.objects.create(telegram_id=222)
        TelegramBotUser.objects.create(bot=self.bot, user=user)
        account = ShopAccount.objects.create(bot=self.bot, telegram_bot_id=self.bot.telegram_id, user=user)
        product = ShopProduct.objects.create(bot=self.bot, name="普通商品", currency="USDT", price_sun=10)
        account.orders.create(
            product=product, product_name=product.name, quantity=1, request_id=uuid4(),
            unit_price_sun=10, total_sun=10, currency="USDT",
        )
        account.recharges.create(tx_id="ab" * 32, receiving_address="demo")
        center = "/api/commerce/order-center/"
        for key, hidden, visible in (("orders", "shop", "recharge"), ("recharge", "recharge", "shop")):
            with self.subTest(key=key):
                self.disable(key)
                result = self.client.get(center).json()
                self.assertEqual(result["count"], 1)
                self.assertEqual(result["results"][0]["kind"], visible)
                self.assertIsNone(result["summary"][hidden])
                self.assertIsNotNone(result["summary"][visible])
                self.assertEqual(self.client.get("/api/commerce/recharge-bots/").status_code, 200)
                ModuleSwitch.objects.filter(key=key).delete()
        self.disable("recharge")
        staff = get_user_model().objects.create_user("module-reviewer", is_staff=True)
        staff.groups.add(Group.objects.get(name=COMMERCE_REVIEWER_GROUP))
        self.client.force_login(staff)
        self.assertEqual(self.client.get(center).status_code, 403)
        self.client.force_login(self.admin)
        self.disable("orders")
        self.assertEqual(self.client.get(center).status_code, 403)
        self.disable("commerce")
        with CaptureQueriesContext(connection) as queries:
            row, = self.client.get("/api/users/", {"bot": self.bot.pk}).json()["results"]
        self.assertFalse(any(ShopAccount._meta.db_table in query["sql"] for query in queries))
        self.assertFalse({"trx_balance", "usdt_balance"}.intersection(row))

    def test_log_module_preserves_history_and_local_switches(self):
        self.client.post("/api/bots/", {"name": "开启"}, format="json")
        self.disable("logs")
        self.assertTrue(get_tron_scan_log_enabled())
        self.client.post("/api/bots/", {"name": "保留记录"}, format="json")
        update_log_settings(operation_log_enabled=False, tron_scan_log_enabled=False)
        self.assertFalse(get_tron_scan_log_enabled())
        self.client.post("/api/bots/", {"name": "关闭"}, format="json")
        self.assertEqual(OperationLog.objects.count(), 2)
        self.assertEqual(self.client.get("/api/logs/").json()["count"], 2)
        update_log_settings(operation_log_enabled=True, tron_scan_log_enabled=True)
        self.assertTrue(get_tron_scan_log_enabled())
        self.client.post("/api/bots/", {"name": "恢复"}, format="json")
        self.assertEqual(self.client.get("/api/logs/").json()["count"], 3)

    def test_switch_storage_failure_denies_mutations(self):
        with patch("botcore.api.module_middleware.disabled_modules", side_effect=DatabaseError("敏感内容")):
            response = self.client.delete(f"/api/bots/{self.bot.pk}/")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("敏感内容", response.json()["detail"])
        self.assertTrue(TelegramBot.objects.filter(pk=self.bot.pk).exists())
