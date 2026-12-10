from unittest.mock import patch

from django.db import OperationalError
from django.test import TestCase
from rest_framework.test import APIClient

from botcore.models import OperationLog, TelegramBot
from botcore.services.operation_logs import MAX_OPERATION_LOG_ENTRIES


LOG_LIST = "/api/logs/"
LOG_SETTINGS = "/api/logs/settings/"
LOGGER = "botcore.operation_log_middleware"


class OperationLogApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_toggle_persists_for_other_clients_and_preserves_history(self):
        self.assertEqual(self.client.get(LOG_SETTINGS).json(), {
            "operation_log_enabled": True, "tron_scan_log_enabled": True,
        })
        self.client.post("/api/bots/", {"name": "首次创建"}, format="json")

        with self.assertNoLogs(LOGGER, level="INFO"):
            for _ in range(2):
                response = self.client.patch(LOG_SETTINGS, {"operation_log_enabled": False}, format="json")
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.json()["operation_log_enabled"])
            other = APIClient()
            self.assertFalse(other.get(LOG_SETTINGS).json()["operation_log_enabled"])
            self.assertEqual(other.post("/api/bots/", {"name": "关闭时创建"}, format="json").status_code, 201)
            self.assertEqual(other.get(LOG_LIST).json()["count"], 1)

        self.client.patch(LOG_SETTINGS, {"operation_log_enabled": True}, format="json")
        with self.assertLogs(LOGGER, level="INFO") as logs:
            self.assertEqual(other.post("/api/bots/", {"name": "开启时创建"}, format="json").status_code, 201)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("operation.completed resource=bots action=create status_code=201", logs.output[0])
        self.assertEqual(other.get(LOG_LIST).json()["count"], 2)

    def test_settings_accept_only_an_explicit_json_boolean(self):
        for payload in (
            {},
            {"operation_log_enabled": "false"},
            {"operation_log_enabled": 0},
            {"tron_scan_log_enabled": "false"},
            {"operation_log_enabled": False, "tron_scan_log_enabled": None},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.client.patch(LOG_SETTINGS, payload, format="json").status_code, 400)
        self.assertTrue(self.client.get(LOG_SETTINGS).json()["operation_log_enabled"])

    def test_switches_can_be_updated_independently(self):
        scanner = self.client.patch(LOG_SETTINGS, {"tron_scan_log_enabled": False}, format="json")
        self.assertEqual(scanner.json(), {"operation_log_enabled": True, "tron_scan_log_enabled": False})
        created = self.client.post("/api/bots/", {"name": "仍记录后台操作"}, format="json")
        self.assertEqual(created.status_code, 201)
        self.assertEqual(self.client.get(LOG_LIST).json()["count"], 1)

        operations = self.client.patch(LOG_SETTINGS, {"operation_log_enabled": False}, format="json")
        self.assertEqual(operations.json(), {"operation_log_enabled": False, "tron_scan_log_enabled": False})
        both = self.client.patch(LOG_SETTINGS, {
            "operation_log_enabled": True, "tron_scan_log_enabled": True,
        }, format="json")
        self.assertEqual(both.json(), {"operation_log_enabled": True, "tron_scan_log_enabled": True})

    def test_records_allowlisted_results_without_request_secrets(self):
        sensitive_values = ("1:synthetic-token", "synthetic-query", "synthetic-name", "synthetic-tron-key")
        token, query, name, key = sensitive_values
        with self.assertLogs(LOGGER, level="INFO") as logs:
            bot = self.client.post(f"/api/bots/?private={query}", {"name": name, "token": token}, format="json")
            self.assertEqual(bot.status_code, 201)
            bot_id = bot.json()["id"]
            updated = self.client.patch(f"/api/bots/{bot_id}.json", {"enabled": True}, format="json")
            self.assertEqual(updated.status_code, 200)
            self.assertEqual(self.client.post("/api/telegram-accounts/login/code/", {}, format="json").status_code, 400)
            self.assertEqual(self.client.patch("/api/settings/", {"tron_api_key": key}, format="json").status_code, 200)
            self.assertEqual(self.client.delete(f"/api/bots/{bot_id}/").status_code, 204)

        response = self.client.get(LOG_LIST)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        records = response.json()["results"]
        self.assertEqual(
            [(entry["resource"], entry["action"], entry["status_code"]) for entry in records],
            [
                ("bots", "delete", 204),
                ("settings", "update_settings", 200),
                ("telegram-accounts", "login_code", 400),
                ("bots", "update", 200),
                ("bots", "create", 201),
            ],
        )
        self.assertEqual(len(logs.output), len(records))
        for entry in records:
            self.assertEqual(set(entry), {"id", "created_at", "resource", "action", "status_code", "duration_ms"})
            self.assertGreaterEqual(entry["duration_ms"], 0)
        for value in sensitive_values:
            self.assertNotIn(value, response.content.decode())
            self.assertNotIn(value, "\n".join(logs.output))

    def test_reads_and_unregistered_writes_are_ignored(self):
        with self.assertNoLogs(LOGGER, level="INFO"):
            self.assertEqual(self.client.get("/api/bots/").status_code, 200)
            self.assertEqual(self.client.options("/api/bots/").status_code, 200)
            self.assertEqual(self.client.put("/api/settings/", {}, format="json").status_code, 405)
            self.assertEqual(self.client.post(LOG_LIST, {}, format="json").status_code, 405)
            self.assertEqual(self.client.post("/api/not-registered/", {}, format="json").status_code, 404)
        self.assertEqual(self.client.get(LOG_LIST).json()["results"], [])

    def test_retention_and_pagination_keep_newest_results_first(self):
        OperationLog.objects.bulk_create([
            OperationLog(resource="bots", action="create", status_code=201, duration_ms=1)
            for _ in range(MAX_OPERATION_LOG_ENTRIES)
        ])
        oldest_id = OperationLog.objects.last().pk
        self.client.post("/api/bots/", {"name": "最新创建"}, format="json")
        first = self.client.get(LOG_LIST, {"page_size": 1}).json()
        second = self.client.get(LOG_LIST, {"page_size": 1, "page": 2}).json()
        self.assertEqual(first["count"], MAX_OPERATION_LOG_ENTRIES)
        self.assertIsNotNone(first["next"])
        self.assertGreater(first["results"][0]["id"], second["results"][0]["id"])
        self.assertFalse(OperationLog.objects.filter(pk=oldest_id).exists())

    def test_log_storage_failure_does_not_change_business_response(self):
        with (
            patch(
                "botcore.operation_log_middleware.record_operation_log",
                side_effect=OperationalError("synthetic-db-secret"),
            ),
            self.assertLogs(LOGGER, level="INFO") as logs,
        ):
            for name in ("仍可创建", "继续创建"):
                self.assertEqual(self.client.post("/api/bots/", {"name": name}, format="json").status_code, 201)

        self.assertTrue(TelegramBot.objects.filter(name="仍可创建").exists())
        self.assertEqual(len(logs.output), 1)
        self.assertIn("operation.log_unavailable error_type=OperationalError", logs.output[0])
        self.assertNotIn("synthetic-db-secret", logs.output[0])
        self.assertEqual(self.client.get(LOG_LIST).json()["count"], 0)
