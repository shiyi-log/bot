"""验证运行连接设置的权限、同源写入及响应脱敏。"""

import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import call, patch

from django.contrib.auth import get_user_model
from django.db import OperationalError, connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from redis.exceptions import AuthenticationError, TimeoutError as RedisTimeoutError

from config.runtime_connections import RuntimeConnections


@override_settings(
    DEBUG=False,
    BOT_LOCAL_SUPPORT_SETTINGS=False,
    ALLOWED_HOSTS=["testserver", "127.0.0.1", "[::1]", "console.example.test"],
)
class RuntimeConnectionsApiTests(TestCase):
    URL = "/api/runtime-connections/"
    LOCAL = {"HTTP_HOST": "127.0.0.1:2000", "REMOTE_ADDR": "127.0.0.1"}
    MYSQL = "mysql://synthetic-user:synthetic-mysql-secret@db.example.test/bot"
    REDIS = "rediss://synthetic-user:synthetic-redis-secret@cache.example.test/2"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.admin = users.create_superuser(username="connection-admin")
        cls.staff = users.create_user(username="connection-staff", is_staff=True)

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.path = Path(self.enterContext(TemporaryDirectory())) / ".runtime-connections.json"
        self.connections = RuntimeConnections(self.path, tron_redis_dotenv=self.REDIS)
        self.status = {
            "database": {
                "configured": False, "source": "default", "editable": True,
                "engine": connection.vendor,
                "options": {"port": 3306, "username_configured": False, "password_configured": False},
            },
            "redis": {
                "configured": True, "source": "settings", "editable": True,
                "options": {
                    "port": 6379, "username_configured": True, "password_configured": True, "db": 2, "tls": True,
                },
            },
            "restart_required": False,
        }
        self.enterContext(override_settings(RUNTIME_CONNECTIONS=self.connections, TRON_REDIS_URL=self.REDIS))
        self.from_url = self.enterContext(patch("redis.Redis.from_url"))
        self.redis = self.from_url.return_value
        self.redis.ping.return_value = True

    def patch(self, payload, **headers):
        return self.client.patch(self.URL, payload, content_type="application/json", **headers)

    def assert_connected(self, result, expected):
        self.assertIsNotNone(datetime.fromisoformat(result["checked_at"]).tzinfo)
        expected = {**expected, "status": "connected", "checked_at": result["checked_at"]}
        self.assertEqual(result, expected)

    def test_external_read_and_write_require_active_django_superuser(self):
        response = self.client.get(self.URL, HTTP_AUTHORIZATION="Bearer synthetic-vben-token")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "runtime_connections_forbidden")
        self.client.force_login(self.staff)
        session = self.client.get(reverse("private-support-session")).json()
        denied = self.patch({"database_url": self.MYSQL}, HTTP_X_CSRFTOKEN=session["csrf_token"])
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(denied.json()["code"], "runtime_connections_forbidden")
        self.assertFalse(self.path.exists())
        self.from_url.assert_not_called()

    @override_settings(DEBUG=True, BOT_LOCAL_SUPPORT_SETTINGS=True)
    def test_signed_in_staff_cannot_inherit_local_launcher_connection_access(self):
        self.client.force_login(self.staff)
        session = self.client.get(reverse("private-support-session"), **self.LOCAL).json()
        self.assertEqual(self.client.get(self.URL, **self.LOCAL).status_code, 403)
        result = self.patch({"database_url": self.MYSQL}, HTTP_X_CSRFTOKEN=session["csrf_token"], **self.LOCAL)
        self.assertEqual(result.status_code, 403)
        self.assertEqual(result.json()["code"], "runtime_connections_forbidden")
        self.assertFalse(self.path.exists())
        self.from_url.assert_not_called()

    @override_settings(DEBUG=True, BOT_LOCAL_SUPPORT_SETTINGS=True)
    def test_local_access_rejects_proxies_and_nonloopback_host_or_peer(self):
        for extra in (
            {"HTTP_HOST": "console.example.test"},
            {"REMOTE_ADDR": "192.0.2.42"},
            {"HTTP_FORWARDED": "for=192.0.2.42"},
            {"HTTP_X_FORWARDED_FOR": "127.0.0.1"},
            {"HTTP_CF_CONNECTING_IP": "127.0.0.1"},
            {"HTTP_X_REAL_IP": "192.0.2.42"},
        ):
            with self.subTest(extra=extra):
                response = self.client.get(self.URL, **{**self.LOCAL, **extra})
                self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get(self.URL, **self.LOCAL).status_code, 200)
        self.assertEqual(self.client.get(self.URL, HTTP_HOST="[::1]:2000", REMOTE_ADDR="::1").status_code, 200)

    @override_settings(DEBUG=True, BOT_LOCAL_SUPPORT_SETTINGS=True)
    def test_local_save_requires_same_origin_csrf_and_hides_connection_strings(self):
        bootstrap = self.client.get(self.URL, **self.LOCAL)
        self.assertEqual(bootstrap.status_code, 200)
        self.assertIn("no-store", bootstrap["Cache-Control"])
        metadata = bootstrap.json()
        token = metadata.pop("csrf_token")
        self.assertTrue(token)
        self.assertFalse(metadata["restart_required"])
        for key in ("database", "redis"):
            self.assert_connected(metadata[key], self.status[key])
        self.assertIn("csrftoken", self.client.cookies)

        payload = {"database_url": self.MYSQL, "tron_redis_url": self.REDIS}
        origin = "http://127.0.0.1:2000"
        self.assertEqual(self.patch(payload, HTTP_ORIGIN=origin, **self.LOCAL).status_code, 403)
        self.assertEqual(self.patch(
            payload, HTTP_X_CSRFTOKEN=token, HTTP_ORIGIN="http://127.0.0.1:2001", **self.LOCAL,
        ).status_code, 403)
        self.assertFalse(self.path.exists())

        saved = self.patch(payload, HTTP_X_CSRFTOKEN=token, HTTP_ORIGIN=origin, **self.LOCAL)
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(saved.json()["restart_required"])
        self.assertIn("no-store", saved["Cache-Control"])
        self.assertNotContains(saved, "synthetic-mysql-secret")
        self.assertNotContains(saved, "synthetic-redis-secret")
        self.assertNotContains(saved, "db.example.test")
        self.assertNotContains(saved, "cache.example.test")
        self.assertEqual(json.loads(self.path.read_text()), payload)
        self.assertEqual(self.connections.database_url, "")
        self.assertEqual(self.connections.tron_redis_url, self.REDIS)

        with override_settings(RUNTIME_CONNECTIONS=RuntimeConnections(self.path)):
            resumed = self.client.get(self.URL, **self.LOCAL).json()
        self.assertFalse(resumed["restart_required"])
        self.assert_connected(resumed["database"], {
            "configured": True, "source": "settings", "editable": True, "engine": connection.vendor,
            "options": {"port": 3306, "username_configured": True, "password_configured": True},
        })

    def test_disabled_storage_refuses_even_a_django_superuser(self):
        with override_settings(RUNTIME_CONNECTIONS=RuntimeConnections(None)):
            for user in (None, self.admin):
                if user is not None:
                    self.client.force_login(user)
                rejected = self.client.get(self.URL)
                self.assertEqual(rejected.status_code, 403)
                self.assertEqual(rejected.json()["code"], "runtime_connections_unavailable")
        self.assertFalse(self.path.exists())
        self.from_url.assert_not_called()

    def test_superuser_can_clear_only_the_submitted_field(self):
        self.client.force_login(self.admin)
        boot = self.client.get(self.URL)
        self.assertEqual(boot.status_code, 200)
        result = self.patch({"database_url": ""}, HTTP_X_CSRFTOKEN=boot.json()["csrf_token"])
        self.assertEqual(result.status_code, 200)
        self.assertFalse(result.json()["restart_required"])
        self.assert_connected(result.json()["redis"], self.status["redis"])
        self.assertEqual(json.loads(self.path.read_text()), {"database_url": ""})

    def test_invalid_field_rejects_both_writes_without_echoing_password(self):
        self.client.force_login(self.admin)
        token = self.client.get(self.URL).json()["csrf_token"]
        response = self.patch({
            "database_url": self.MYSQL,
            "tron_redis_url": "https://synthetic-redis-secret@cache.example.test/",
        }, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.json()["field_errors"]), {"tron_redis_url"})
        self.assertNotContains(response, "synthetic-redis-secret", status_code=400)
        self.assertFalse(self.path.exists())
        self.from_url.assert_called_once()

    def test_environment_override_rejects_both_writes(self):
        self.client.force_login(self.admin)
        with override_settings(RUNTIME_CONNECTIONS=RuntimeConnections(self.path, database_env=self.MYSQL)):
            boot = self.client.get(self.URL).json()
            self.assert_connected(boot["database"], {
                "configured": True, "source": "environment", "editable": False, "engine": connection.vendor,
            })
            response = self.patch({"database_url": "", "tron_redis_url": self.REDIS}, HTTP_X_CSRFTOKEN=boot["csrf_token"])
        self.assertEqual(response.status_code, 409)
        self.assertEqual(set(response.json()["field_errors"]), {"database_url"})
        self.assertFalse(self.path.exists())

    def test_read_only_checks_hit_active_connections_and_never_open_a_pending_target(self):
        self.client.force_login(self.admin)
        with CaptureQueriesContext(connection) as queries:
            boot = self.client.get(self.URL).json()
        sql = [query["sql"] for query in queries]
        self.assertIn("SELECT 1", sql)
        self.assertTrue(all(statement.startswith("SELECT") for statement in sql))
        self.assertEqual(self.redis.method_calls, [call.get_connection_kwargs(), call.ping(), call.close()])
        self.assertFalse(self.path.exists())

        pending = "rediss://:synthetic-new-secret@other.example.test/1"
        response = self.patch({"tron_redis_url": pending}, HTTP_X_CSRFTOKEN=boot["csrf_token"])
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["restart_required"])
        self.assertEqual(response.json()["redis"]["status"], "connected")
        self.assertEqual([entry.args[0] for entry in self.from_url.call_args_list], [self.REDIS, self.REDIS])

    def test_redis_fallback_uses_probe_limits_and_redacts_invalid_driver_options(self):
        self.client.force_login(self.admin)
        fallback = self.REDIS + "?socket_connect_timeout=30&socket_timeout=60"
        options = {"socket_connect_timeout": 30, "socket_timeout": 60, "db": 2}
        self.redis.get_connection_kwargs.return_value = options
        with override_settings(TRON_REDIS_URL="", REDIS_URL=fallback):
            self.assertEqual(self.client.get(self.URL).json()["redis"]["status"], "connected")
            self.from_url.assert_called_once_with(fallback)
            self.assertEqual(options["retry"].get_retries(), 0)
            self.assertEqual(options["socket_connect_timeout"], 1)
            self.assertEqual(options["socket_timeout"], 1)
            self.assertEqual(options["db"], 2)
            self.from_url.side_effect = ValueError(fallback)
            response = self.client.get(self.URL)
        self.assertNotContains(response, "synthetic-")
        self.assertNotContains(response, "example.test")
        self.assertEqual(response.json()["redis"]["status"], "disconnected")
        self.assertEqual(response.json()["database"]["status"], "connected")

    @override_settings(TRON_REDIS_URL="", REDIS_URL="")
    def test_no_active_redis_skips_probe_even_when_new_url_is_saved(self):
        self.client.force_login(self.admin)
        with override_settings(RUNTIME_CONNECTIONS=RuntimeConnections(self.path)):
            boot = self.client.get(self.URL).json()
            saved = self.patch({"tron_redis_url": self.REDIS}, HTTP_X_CSRFTOKEN=boot["csrf_token"]).json()
        self.assertFalse(boot["redis"]["configured"])
        self.assertTrue(saved["redis"]["configured"])
        self.assertTrue(saved["restart_required"])
        self.assertEqual(saved["redis"]["status"], "not_configured")
        self.from_url.assert_not_called()

    def test_probe_errors_are_independent_redacted_and_rechecked(self):
        self.client.force_login(self.admin)
        with patch("botcore.services.runtime_connections.connection") as database:
            database.cursor.side_effect = OperationalError(self.MYSQL)
            response = self.client.get(self.URL)
        self.assertNotContains(response, "synthetic-")
        self.assertEqual(response.json()["database"]["status"], "disconnected")
        self.assertEqual(response.json()["database"]["engine"], connection.vendor)
        self.assertEqual(response.json()["redis"]["status"], "connected")

        self.redis.ping.side_effect = [AuthenticationError(self.REDIS), RedisTimeoutError(self.REDIS), False, True]
        for status in ("disconnected", "disconnected", "disconnected", "connected"):
            with self.subTest(status=status):
                response = self.client.get(self.URL)
                self.assertNotContains(response, "synthetic-")
                self.assertNotContains(response, "example.test")
                self.assertEqual(response.json()["redis"]["status"], status)
                self.assertEqual(response.json()["database"]["status"], "connected")
        self.assertEqual(self.redis.close.call_count, 5)
        self.assertFalse(self.path.exists())

    def test_driver_failure_after_save_does_not_expose_secrets_or_report_a_failed_write(self):
        self.client.force_login(self.admin)
        token = self.client.get(self.URL).json()["csrf_token"]
        with patch("botcore.services.runtime_connections.connection") as database:
            database.cursor.side_effect = RuntimeError(self.MYSQL)
            self.redis.close.side_effect = RuntimeError(self.REDIS)
            response = self.patch({"database_url": self.MYSQL}, HTTP_X_CSRFTOKEN=token)
        self.assertNotContains(response, "synthetic-")
        self.assertNotContains(response, "example.test")
        self.assertTrue(response.json()["restart_required"])
        self.assertEqual(response.json()["database"]["status"], "disconnected")
        self.assertEqual(response.json()["redis"]["status"], "disconnected")
        self.assertEqual(json.loads(self.path.read_text()), {"database_url": self.MYSQL})
