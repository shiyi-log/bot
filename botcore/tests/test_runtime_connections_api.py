"""验证运行连接设置的权限、同源写入及响应脱敏。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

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
            "database": {"configured": False, "source": "default", "editable": True},
            "redis": {"configured": True, "source": "settings", "editable": True},
            "restart_required": False,
        }
        self.enterContext(override_settings(RUNTIME_CONNECTIONS=self.connections))

    def patch(self, payload, **headers):
        return self.client.patch(self.URL, payload, content_type="application/json", **headers)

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
        self.assertEqual(metadata, self.status)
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
        self.assertEqual(resumed["database"], {"configured": True, "source": "settings", "editable": True})

    def test_disabled_storage_refuses_even_a_django_superuser(self):
        with override_settings(RUNTIME_CONNECTIONS=RuntimeConnections(None)):
            for user in (None, self.admin):
                if user is not None:
                    self.client.force_login(user)
                rejected = self.client.get(self.URL)
                self.assertEqual(rejected.status_code, 403)
                self.assertEqual(rejected.json()["code"], "runtime_connections_unavailable")
        self.assertFalse(self.path.exists())

    def test_superuser_can_clear_only_the_submitted_field(self):
        self.client.force_login(self.admin)
        boot = self.client.get(self.URL)
        self.assertEqual(boot.status_code, 200)
        result = self.patch({"database_url": ""}, HTTP_X_CSRFTOKEN=boot.json()["csrf_token"])
        self.assertEqual(result.status_code, 200)
        self.assertFalse(result.json()["restart_required"])
        self.assertEqual(result.json()["redis"], self.status["redis"])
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

    def test_environment_override_rejects_both_writes(self):
        self.client.force_login(self.admin)
        with override_settings(RUNTIME_CONNECTIONS=RuntimeConnections(self.path, database_env=self.MYSQL)):
            boot = self.client.get(self.URL).json()
            self.assertEqual(boot["database"], {"configured": True, "source": "environment", "editable": False})
            response = self.patch({"database_url": "", "tron_redis_url": self.REDIS}, HTTP_X_CSRFTOKEN=boot["csrf_token"])
        self.assertEqual(response.status_code, 409)
        self.assertEqual(set(response.json()["field_errors"]), {"database_url"})
        self.assertFalse(self.path.exists())
