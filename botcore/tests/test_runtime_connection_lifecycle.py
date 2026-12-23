"""验证配置版本与当前进程分离，所有连接和文件均为隔离替身。"""

import json
import os
import runpy
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import Client, TestCase, override_settings

from config.runtime_connections import RuntimeConnections


@override_settings(
    DEBUG=True, BOT_LOCAL_SUPPORT_SETTINGS=True, ALLOWED_HOSTS=["127.0.0.1"], TRON_REDIS_URL="", REDIS_URL="",
)
class ConnectionLifecycleTests(TestCase):
    url = "/api/runtime-connections/"
    database = "mysql://demo:synthetic@db.example.test/app"
    redis = "rediss://:synthetic@cache.example.test/4"

    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "connections.json"
        self.running = RuntimeConnections(self.path, redis_fallback=self.redis)
        self.enterContext(override_settings(RUNTIME_CONNECTIONS=self.running, TRON_REDIS_URL=self.redis))
        self.redis_client = self.enterContext(patch("redis.Redis.from_url")).return_value
        self.redis_client.ping.return_value = True
        self.client = Client(enforce_csrf_checks=True, HTTP_HOST="127.0.0.1:2000", REMOTE_ADDR="127.0.0.1")
        self.initial = self.client.get(self.url).json()

    def submit(self, version, **changes):
        return self.client.patch(
            self.url, {"expected_revision": version, **changes}, content_type="application/json",
            HTTP_X_CSRFTOKEN=self.initial["csrf_token"],
        )

    def test_control_audit_survives_disabled_operation_log_without_exposing_input(self):
        previous = self.initial["revision"]
        with self.assertLogs("botcore.control_audit", level="INFO") as audit:
            disabled = self.client.patch(
                "/api/logs/settings/", {"operation_log_enabled": False}, content_type="application/json",
                HTTP_X_CSRFTOKEN=self.initial["csrf_token"],
            )
            saved = self.submit(previous, database_url=self.database)
            conflict = self.submit(previous, database_url="")
            invalid = self.submit(previous, database_url="  ")
            restored = self.submit(saved.json()["revision"], restore_startup=["database"])
            with patch("config.runtime_connections.os.replace", side_effect=OSError("synthetic")):
                failed = self.submit(restored.json()["revision"], database_url=self.database)
        expected = [
            (disabled, "log_settings", 200, "acknowledged"),
            (saved, "connection_save", 200, "acknowledged"),
            (conflict, "connection_save", 409, "rejected"),
            (invalid, "connection_save", 400, "rejected"),
            (restored, "connection_restore", 200, "acknowledged"),
            (failed, "connection_save", 503, "unknown"),
        ]
        refs = set()
        for log, (response, action, status, outcome) in zip(audit.output, expected, strict=True):
            self.assertEqual(response.status_code, status)
            ref = response["X-Control-Audit-Id"]
            self.assertRegex(ref, r"^[0-9a-f]{32}$")
            refs.add(ref)
            self.assertIn(f"ref={ref} action={action} status_code={status} outcome={outcome}", log)
            for private in ("synthetic", "example.test", "mysql://", "rediss://", previous, self.initial["csrf_token"]):
                self.assertNotIn(private, log)
        self.assertEqual(len(refs), len(expected))
        self.assertEqual(self.client.get("/api/logs/").json()["count"], 0)

    def test_versions_survive_restart_without_altering_legacy_file_format(self):
        previous = self.initial["revision"]
        old = self.initial["lifecycle"]["database"]
        self.assertIsNone(old["saved_version"])
        self.assertEqual(old["effective_version"], old["next_start_version"])
        result = self.submit(previous, database_url=self.database)
        self.assertEqual(result.status_code, 200)
        for private in ("synthetic", "example.test", "mysql://", "rediss://"):
            self.assertNotContains(result, private)
        current = result.json()
        self.assertNotEqual(current["revision"], previous)
        self.assertEqual(current["save_result"], {"state": "saved", "verified": True, "before_revision": previous})
        self.assertEqual(json.loads(self.path.read_text()), {"database_url": self.database})
        pending = current["lifecycle"]["database"]
        self.assertEqual(pending["effective_at"], old["effective_at"])
        self.assertIsNotNone(datetime.fromisoformat(pending["effective_at"]).tzinfo)
        self.assertEqual(pending["effective_version"], old["effective_version"])
        self.assertEqual(pending["saved_version"], pending["next_start_version"])
        self.assertTrue(pending["pending_restart"])
        self.assertFalse(current["lifecycle"]["redis"]["pending_restart"])
        self.assertEqual(self.client.get(self.url).json()["revision"], current["revision"])
        with patch("config.runtime_connections.os.replace") as replace:
            same = self.submit(current["revision"], database_url=self.database).json()
        self.assertEqual(same["save_result"]["state"], "unchanged")
        self.assertEqual(same["revision"], current["revision"])
        replace.assert_not_called()
        restarted = RuntimeConnections(self.path, redis_fallback=self.redis).status(include_options=True)
        self.assertFalse(restarted["restart_required"])
        self.assertEqual(restarted["lifecycle"]["database"]["effective_version"], pending["next_start_version"])

    def test_conflict_and_invalid_preconditions_never_modify_either_target(self):
        previous = self.initial["revision"]
        self.running.save({"database_url": self.database})
        before = self.path.read_bytes()
        changed = self.submit(previous, database={"name": "new"}, redis={"db": 1})
        self.assertEqual(changed.status_code, 409)
        self.assertEqual(changed.json()["code"], "runtime_connections_conflict")
        for version in (None, "", "synthetic", 123, {}, []):
            self.assertEqual(self.submit(version, database_url="").status_code, 400)
        self.assertEqual(self.submit(previous).status_code, 400)
        self.assertEqual(self.path.read_bytes(), before)

    def test_two_concurrent_writers_using_same_revision_cannot_both_succeed(self):
        from config.runtime_connections import RuntimeConnectionConflict

        ready = Barrier(2)

        def write(db):
            ready.wait(timeout=5)
            try:
                self.running.save({"redis": {"db": db}}, expected_revision=self.initial["revision"])
            except RuntimeConnectionConflict:
                return False
            return True

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertCountEqual(workers.map(write, [2, 3]), [True, False])

    def test_explicit_clear_and_environment_precedence_are_visible(self):
        fallback = self.initial["lifecycle"]["redis"]
        self.assertTrue(fallback["fallback_used"])
        self.assertEqual(fallback["fallback_source"], "environment")
        saved = self.submit(self.initial["revision"], tron_redis_url="").json()["lifecycle"]["redis"]
        self.assertTrue(saved["fallback_used"])
        self.assertFalse(saved["pending_restart"])
        self.assertNotEqual(saved["saved_version"], saved["next_start_version"])
        self.running.save({"database_url": self.database})
        managed = RuntimeConnections(self.path, database_env="").status(include_options=True)
        mysql = managed["lifecycle"]["database"]
        self.assertNotEqual(mysql["saved_version"], mysql["effective_version"])
        self.assertEqual(mysql["next_start_version"], mysql["effective_version"])
        self.assertFalse(managed["database"]["editable"])

    def test_restore_startup_uses_original_overrides_and_preserves_other_pending_changes(self):
        self.running.save({"database_url": self.database})
        startup = RuntimeConnections(self.path, redis_fallback=self.redis)
        with override_settings(RUNTIME_CONNECTIONS=startup):
            startup.save({"database": {"name": "new"}, "redis": {"db": 7}})
            before = self.client.get(self.url).json()
            version = before["revision"]
            self.assertEqual(self.submit(version, restore_startup=["database"], redis={"db": 2}).status_code, 400)
            self.assertEqual(self.submit(version, restore_startup=["unknown"]).status_code, 400)
            self.assertEqual(self.submit(version, restore_startup=[]).status_code, 400)
            self.assertEqual(self.submit(version, restore_startup=[{}]).status_code, 400)
            restored = self.submit(version, restore_startup=["database"]).json()
            self.assertEqual(json.loads(self.path.read_text())["database_url"], self.database)
            self.assertFalse(restored["lifecycle"]["database"]["pending_restart"])
            self.assertTrue(restored["lifecycle"]["redis"]["pending_restart"])
            self.assertEqual(self.submit(version, restore_startup=["redis"]).status_code, 409)
            finished = self.submit(restored["revision"], restore_startup=["redis"]).json()
            self.assertEqual(json.loads(self.path.read_text()), {"database_url": self.database})
            self.assertFalse(finished["restart_required"])
            self.assertTrue(finished["lifecycle"]["redis"]["fallback_used"])

    def test_failed_read_back_never_returns_verified_save(self):
        with patch.object(self.running, "_read", side_effect=[{}, {}]):
            result = self.submit(self.initial["revision"], database_url=self.database)
        self.assertEqual(result.status_code, 503)
        self.assertNotIn("save_result", result.json())
        self.assertTrue(self.client.get(self.url).json()["restart_required"])

    def test_no_restore_of_active_or_equivalent_override_even_in_mixed_request(self):
        result = self.submit(self.initial["revision"], database_url=self.database, tron_redis_url="").json()
        version = result["revision"]
        self.assertFalse(result["lifecycle"]["redis"]["pending_restart"])
        existing = self.path.read_bytes()
        for items in (["redis"], ["database", "redis"]):
            self.assertEqual(self.submit(version, restore_startup=items).status_code, 400)
            self.assertEqual(self.path.read_bytes(), existing)
        no_version = self.client.patch(
            self.url, {"restore_startup": ["database"]}, content_type="application/json",
            HTTP_X_CSRFTOKEN=self.initial["csrf_token"],
        )
        self.assertEqual(no_version.status_code, 400)
        self.assertEqual(self.path.read_bytes(), existing)

    def test_secret_key_rotation_invalidates_previous_revision_without_touching_storage(self):
        with override_settings(SECRET_KEY="different-isolated-test-key"):
            new_status = self.client.get(self.url).json()
            self.assertNotEqual(self.initial["revision"], new_status["revision"])
            self.assertFalse(new_status["restart_required"])
            self.assertEqual(self.submit(self.initial["revision"], database_url=self.database).status_code, 409)
        self.assertFalse(self.path.exists())

    def test_failed_boot_preserves_invalid_file_until_paired_settings_are_restored(self):
        isolated = self.path.parent
        source = Path(__file__).resolve().parents[2] / "config" / "settings.py"
        boot_module = isolated / "config" / "settings.py"
        boot_module.parent.mkdir()
        shutil.copyfile(source, boot_module)
        path = isolated / ".runtime-connections.json"
        RuntimeConnections(path).save({"database_url": self.database, "tron_redis_url": self.redis})
        backup = path.read_bytes()
        with patch.dict(os.environ, {
            "SECRET_KEY": "synthetic-key-for-configuration-rehearsal",
            "CONFIG_ENCRYPTION_KEY": "synthetic-key-for-encryption-rehearsal",
        }, clear=True), patch("socket.getaddrinfo", side_effect=AssertionError("禁止连接外部服务")):
            before = runpy.run_path(str(boot_module))
            expected = before["RUNTIME_CONNECTIONS"].status(include_options=True)["lifecycle"]
            path.write_bytes(b'{"database_url": "synthetic-broken"')
            broken = path.read_bytes()
            with self.assertRaises(ImproperlyConfigured) as failure:
                runpy.run_path(str(boot_module))
            self.assertIn("保持停服", str(failure.exception))
            self.assertNotIn("synthetic", str(failure.exception))
            self.assertEqual(path.read_bytes(), broken)
            path.write_bytes(backup)
            recovered = runpy.run_path(str(boot_module))
        self.assertEqual(before["TRON_REDIS_PREFIX"], recovered["TRON_REDIS_PREFIX"])
        actual = recovered["RUNTIME_CONNECTIONS"].status(include_options=True)["lifecycle"]
        for key in ("database", "redis"):
            self.assertEqual(expected[key]["effective_version"], actual[key]["effective_version"])
            self.assertFalse(actual[key]["pending_restart"])
