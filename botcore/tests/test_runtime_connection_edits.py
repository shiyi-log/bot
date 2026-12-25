"""连接设置局部更新和敏感字段的回归测试。"""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

from django.test import Client, SimpleTestCase, TestCase, override_settings

from config.database import database_settings
from config.runtime_connections import RuntimeConnections, RuntimeConnectionValidationError


MYSQL = "mysql://fixture-user:fixture%40secret@db.example.test/old_name"
REDIS = "rediss://:fixture%23secret@[::1]:6380?db=5"


class ConnectionEditTests(SimpleTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / ".runtime-connections.json"
        self.running = RuntimeConnections(self.path, database_dotenv=MYSQL, tron_redis_dotenv=REDIS)

    def test_merge_uses_latest_saved_credentials_and_retry_is_idempotent(self):
        self.running.save({"database": {"password": "新的 @:/#% 密码"}, "redis": {"password": "test@:/#%"}})
        updates = {"database": {"name": "new#name", "password": ""}, "redis": {"db": 0, "password": "  "}}
        result = self.running.save(updates)
        self.assertTrue(result["restart_required"])
        self.assertEqual(self.running.database_url, MYSQL)
        self.assertEqual(self.running.tron_redis_url, REDIS)
        restarted = RuntimeConnections(self.path)
        sql = database_settings(self.path.parent, "", restarted.database_url)
        self.assertEqual((sql["USER"], sql["PASSWORD"], sql["NAME"]), ("fixture-user", "新的 @:/#% 密码", "new#name"))
        redis = urlsplit(restarted.tron_redis_url)
        self.assertEqual((redis.hostname, redis.port, redis.path, redis.scheme), ("::1", 6380, "/0", "rediss"))
        self.assertEqual(unquote(redis.password), "test@:/#%")
        with patch("config.runtime_connections.os.replace") as replace:
            self.assertFalse(restarted.save(updates)["restart_required"])
            replace.assert_not_called()

    def test_blank_password_only_does_not_pin_dotenv_or_require_restart(self):
        result = self.running.save({"database": {"password": " \t\n "}, "redis": {"password": ""}})
        self.assertFalse(result["restart_required"])
        self.assertFalse(self.path.exists())

    def test_legacy_urls_without_password_keep_it_on_same_target(self):
        self.running.save({
            "database_url": "mysql://fixture-user:@db.example.test:3306/new",
            "tron_redis_url": "rediss://[::1]:6380/3",
        })
        restarted = RuntimeConnections(self.path)
        self.assertEqual(unquote(urlsplit(restarted.database_url).password), "fixture@secret")
        self.assertEqual(unquote(urlsplit(restarted.tron_redis_url).password), "fixture#secret")

    def test_changed_target_requires_new_password_and_rejects_entire_update(self):
        for change in (
            {"database": {"host": "other.example.test"}}, {"database": {"port": 3307}},
            {"database": {"username": "new-user", "password": ""}}, {"redis": {"tls": False}},
            {"redis": {"host": "other.example.test"}}, {"redis": {"port": 6379}},
            {"redis": {"username": "new-user"}}, {"tron_redis_url": "redis://other.example.test/4"},
            {"database_url": "mysql://fixture-user:%20@other.example.test/new"},
        ):
            with self.subTest(field=next(iter(change))):
                with self.assertRaises(RuntimeConnectionValidationError) as error:
                    self.running.save(change)
                self.assertEqual(set(error.exception.field_errors), set(change))
                self.assertNotIn("fixture", repr(error.exception.field_errors))
        self.assertFalse(self.path.exists())

    def test_parallel_edits_of_one_connection_merge_inside_file_lock(self):
        ready = Barrier(2)

        def update(changes):
            ready.wait(timeout=5)
            self.running.save({"redis": changes})

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(update, [{"db": 12}, {"password": "rotated-fixture"}]))
        saved = urlsplit(RuntimeConnections(self.path).tron_redis_url)
        self.assertEqual((saved.path, saved.password), ("/12", "rotated-fixture"))

    def test_unsupported_environment_options_are_not_silently_dropped(self):
        running = RuntimeConnections(self.path, redis_fallback="redis://:fixture@cache.example.test/0?socket_timeout=2")
        self.assertNotIn("options", running.status(include_options=True)["redis"])
        with self.assertRaises(RuntimeConnectionValidationError):
            running.save({"redis": {"db": 1}})
        self.assertFalse(self.path.exists())


@override_settings(DEBUG=True, BOT_LOCAL_SUPPORT_SETTINGS=True, ALLOWED_HOSTS=["127.0.0.1"], TRON_REDIS_URL="")
class ConnectionEditApiTests(TestCase):
    url = "/api/runtime-connections/"

    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / ".runtime-connections.json"
        self.enterContext(override_settings(RUNTIME_CONNECTIONS=RuntimeConnections(self.path)))
        self.client = Client(enforce_csrf_checks=True, HTTP_HOST="127.0.0.1:2000", REMOTE_ADDR="127.0.0.1")
        self.token = self.client.get(self.url).json()["csrf_token"]

    def submit(self, changes):
        return self.client.patch(self.url, changes, content_type="application/json", HTTP_X_CSRFTOKEN=self.token)

    def test_new_connections_use_original_file_format_and_only_return_safe_metadata(self):
        result = self.submit({
            "database": {"host": "db.example.test", "port": 3307, "name": "fixture-name", "username": "fixture@user",
                         "password": "fixture-secret"},
            "redis": {"host": "::1", "port": 6380, "db": 4, "tls": True, "password": "fixture-secret"},
        })
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["database"]["options"], {
            "port": 3307, "username_configured": True, "password_configured": True,
        })
        self.assertEqual(result.json()["redis"]["options"], {
            "port": 6380, "username_configured": False, "password_configured": True, "db": 4, "tls": True,
        })
        self.assertEqual(json.loads(self.path.read_text()), {
            "database_url": "mysql://fixture%40user:fixture-secret@db.example.test:3307/fixture-name",
            "tron_redis_url": "rediss://:fixture-secret@[::1]:6380/4",
        })
        for response in (result, self.client.get(self.url)):
            for sensitive in ("fixture", "example.test", "::1", "mysql://", "rediss://"):
                self.assertNotContains(response, sensitive)

    def test_invalid_or_conflicting_edits_never_partially_write(self):
        for invalid in (
            {}, [], {"db": True}, {"db": -1}, {"db": 2**31}, {"port": 0}, {"port": 65536}, {"port": False},
            {"tls": 1}, {"password": None}, {"host": "a@fixture-secret"}, {"host": "a/b"},
            {"host": "a:123"}, {"host": "bad\nhost"}, {"host": "a%40b"}, {"host": "bad\ud800"},
            {"username": ["fixture-secret"]}, {"fixture-secret": True},
        ):
            result = self.submit({"database_url": MYSQL, "redis": invalid})
            self.assertNotContains(result, "fixture", status_code=400)
        for change in (
            {"database": {"host": "db.example.test"}}, {"database": {"username": "fixture-secret"}, "database_url": MYSQL},
            {"redis": {"db": 1}, "tron_redis_url": REDIS}, {"redis": {"host": "cache", "password": "\x00"}},
        ):
            self.assertNotContains(self.submit(change), "fixture", status_code=400)
        self.assertFalse(self.path.exists())

    def test_read_only_field_rejects_mixed_structured_update(self):
        with override_settings(RUNTIME_CONNECTIONS=RuntimeConnections(self.path, database_env=MYSQL)):
            response = self.submit({"database": {"name": "changed"}, "redis": {"host": "cache"}})
        self.assertNotContains(response, "fixture", status_code=409)
        self.assertEqual(set(response.json()["field_errors"]), {"database"})
        self.assertFalse(self.path.exists())

    def test_managed_opt_in_permits_only_authenticated_read_only_checks(self):
        url = self.url + "?include_managed=1"
        with override_settings(RUNTIME_CONNECTIONS=RuntimeConnections(None, database_env=MYSQL)):
            self.assertEqual(self.client.get(url, REMOTE_ADDR="192.0.2.1").status_code, 403)
            response = self.client.get(url)
            self.assertNotContains(response, "fixture")
            self.assertTrue(response.json()["managed"])
            for key in ("database", "redis"):
                self.assertFalse(response.json()[key]["editable"])
                self.assertNotIn("options", response.json()[key])
                self.assertIn("status", response.json()[key])
            denied = self.client.patch(url, {"redis": {"host": "cache"}}, content_type="application/json",
                                       HTTP_X_CSRFTOKEN=self.token)
            self.assertEqual(denied.status_code, 403)
        self.assertFalse(self.path.exists())
