"""验证模块管理入口、并发更新和运行时依赖关系。"""

import os
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from botcore.models import ModuleSwitch
from botcore.modules import MODULES, disabled_modules, module_enabled, module_snapshot


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
class ModuleManagementTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("module-manager")
        self.client = APIClient()
        self.client.force_login(self.admin)

    def update(self, key, enabled, version=0):
        return self.client.patch(f"/api/modules/{key}/", {"version": version, "enabled": enabled}, format="json")

    def test_superuser_and_csrf_required(self):
        self.client.logout()
        self.assertEqual(self.client.get("/api/modules/").status_code, 401)
        self.client.force_login(get_user_model().objects.create_user("staff", is_staff=True))
        self.assertEqual(self.update("logs", False).status_code, 403)
        self.client = APIClient(enforce_csrf_checks=True)
        self.client.force_login(self.admin)
        self.assertEqual(self.update("logs", False).status_code, 403)
        self.assertFalse(ModuleSwitch.objects.exists())
        session = self.client.get("/api/backoffice/session/").json()
        self.assertIn("modules.manage", session["capabilities"])
        response = self.client.patch(
            "/api/modules/logs/", {"version": 0, "enabled": False}, format="json",
            HTTP_X_CSRFTOKEN=session["csrf_token"],
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(module_enabled("logs"))

    @patch.dict(os.environ, ENABLE_TELEGRAM_ACCOUNT_NETWORK="0")
    def test_fresh_database_parent_and_independent_child_switches(self):
        self.assertEqual(disabled_modules(), {"lightsail", "telegram_account_network"})
        initial = self.client.get("/api/modules/")
        self.assertIn("no-store", initial["Cache-Control"])
        self.assertEqual({item["key"] for item in initial.json()["modules"]}, MODULES.keys())
        self.assertTrue(all(set(spec.requires) <= MODULES.keys() for spec in MODULES.values()))
        self.assertEqual(self.update("commerce", False).status_code, 200)
        self.assertFalse(module_enabled("products"))
        self.assertTrue(module_enabled("tron"))
        self.assertEqual(self.update("orders", False).status_code, 200)
        self.assertEqual(self.update("commerce", True, 1).status_code, 200)
        self.assertTrue(module_enabled("products", "recharge"))
        self.assertFalse(module_enabled("orders"))
        result = self.update("tron", False).json()
        recharge = next(row for row in result["modules"] if row["key"] == "recharge")
        self.assertTrue(recharge["enabled"])
        # 站内充值码和历史单据不依赖查链，新建链上充值单另行检查核验状态。
        self.assertTrue(recharge["effective"])
        self.assertEqual(
            set(self.client.get("/api/backoffice/session/").json()["disabled_modules"]),
            {"orders", "lightsail", "tron", "telegram_account_network"},
        )
        self.assertEqual(self.update("lightsail", True).status_code, 200)
        self.assertTrue(module_enabled("lightsail"))

    def test_stale_and_invalid_writes_cannot_overwrite(self):
        self.assertEqual(self.update("modules", False).status_code, 404)
        for bad in ("false", 1, None):
            self.assertEqual(self.update("tron", bad).status_code, 400)
        self.assertEqual(self.update("tron", True, False).status_code, 400)
        self.assertEqual(self.update("tron", False).status_code, 200)
        self.assertEqual(self.update("tron", True).status_code, 409)
        self.assertEqual(self.update("tron", False, 1).status_code, 200)
        self.assertEqual(self.update("tron", True, 1).status_code, 409)
        self.assertFalse(module_enabled("tron"))

    def test_single_message_snapshot_is_released_even_on_failure(self):
        with self.assertRaises(ValueError), module_snapshot():
            self.assertTrue(module_enabled("telegram"))
            ModuleSwitch.objects.create(key="telegram", enabled=False)
            with self.assertNumQueries(0):
                self.assertTrue(module_enabled("telegram", "buttons"))
            raise ValueError
        self.assertFalse(module_enabled("telegram"))
        self.assertFalse(module_enabled("buttons"))
        self.assertFalse(module_enabled("unknown"))
