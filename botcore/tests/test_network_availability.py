"""升级前后的联网行为。所有外部适配器保持隔离。"""

import os
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from botcore.management.commands.supervise_network_workers import worker_commands
from botcore.models import ModuleSwitch, NetworkSwitch
from botcore.modules import module_enabled, module_states, set_module
from botcore.network import NETWORKS, lock_network, network_enabled, network_enabled_strict, network_snapshot


ACCOUNT_LOGIN_MODULE = "telegram_account_network"


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
class AlwaysOnlineTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_login(get_user_model().objects.create_superuser("network-admin"))
        self.enterContext(patch.dict(os.environ, {f"ENABLE_{k.upper()}_NETWORK": "0" for k in NETWORKS}))

    def test_all_known_routes_are_open_for_fresh_and_upgraded_instances(self):
        self.assertFalse(module_enabled("lightsail"))
        self.assertTrue(set_module("lightsail", enabled=True, version=0))
        for old, environment in ((False, ""), (True, ""), (True, "production")):
            with self.subTest(old=old, environment=environment), override_settings(DJANGO_ENV=environment):
                if old:
                    for key in NETWORKS:
                        NetworkSwitch.objects.update_or_create(pk=key, defaults={"enabled": False, "version": 3})
                    ModuleSwitch.objects.update_or_create(pk=ACCOUNT_LOGIN_MODULE, defaults={"enabled": False, "version": 7})
                self.assertTrue(module_enabled("accounts"))
                snapshot = network_snapshot()
                self.assertEqual(set(snapshot), NETWORKS.keys())
                for key in NETWORKS:
                    self.assertTrue(snapshot[key][0], key)
                    self.assertTrue(network_enabled(key))
                    self.assertTrue(network_enabled_strict(key))
                    self.assertTrue(lock_network(key))
                report = self.client.get("/api/runtime-status/").json()
                self.assertNotIn("networks", report)
                self.assertNotIn("can_manage", report)
                self.assertEqual({s["key"] for s in report["services"]}, set(NETWORKS))
                self.assertTrue(all("enabled" not in s and "switchable" not in s for s in report["services"]))
                self.assertTrue(self.client.get("/api/telegram-accounts/runtime-status/").json()["network_enabled"])
                self.assertFalse(report["broadcast_ready"])
                self.assertFalse(report["recharge_ready"])
                self.assertFalse(network_enabled("unknown"))
                desired = worker_commands()
                self.assertTrue({"run_bot", "scan_tron_blocks", "deliver_tron_notifications"} <= desired)
                self.assertEqual(desired, worker_commands(local_launcher=True, loopback_web=True))
                self.assertEqual(desired, worker_commands(local_launcher=True, with_tron_notifications=True))

    def test_stale_clients_cannot_change_network_through_any_route(self):
        for key in (*NETWORKS, ACCOUNT_LOGIN_MODULE):
            for enabled in (True, False):
                with self.subTest(key=key, enabled=enabled):
                    res = self.client.patch(f"/api/network-controls/{key}/", {
                        "enabled": enabled, "version": 0,
                    }, format="json")
                    self.assertEqual(res.status_code, 404)
        response = self.client.patch(f"/api/modules/{ACCOUNT_LOGIN_MODULE}/", {
            "enabled": False, "version": 0,
        }, format="json")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get("/api/network-controls/").status_code, 404)
        self.assertFalse(NetworkSwitch.objects.exists())
        self.assertFalse(ModuleSwitch.objects.exists())

    def test_business_module_shutdown_still_blocks_work_and_login(self):
        self.assertTrue(set_module("accounts", enabled=False, version=0))
        self.assertFalse(module_enabled("accounts"))
        self.assertNotIn(ACCOUNT_LOGIN_MODULE, {row["key"] for row in module_states()})
        self.assertEqual(self.client.get("/api/telegram-accounts/runtime-status/").status_code, 403)
        self.assertTrue(set_module("telegram", enabled=False, version=0))
        self.assertTrue(set_module("tron", enabled=False, version=0))
        self.assertTrue(worker_commands().isdisjoint({
            "run_bot", "process_private_messages", "deliver_tron_notifications", "scan_tron_blocks", "monitor_tron",
        }))
