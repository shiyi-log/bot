"""只用临时启动文件和真实驱动的离线解析器核对连接编辑语义。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from django.test import Client, SimpleTestCase, TestCase, override_settings
from redis import Redis
from redis.connection import ConnectionPool, parse_url
from redis.exceptions import TimeoutError as RedisTimeoutError

from botcore.services.runtime_connections import _redis_status
from config.runtime_connections import RuntimeConnections, RuntimeConnectionValidationError


class ConnectionOptionsTests(SimpleTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "connections.json"

    def test_legacy_blank_password_does_not_create_a_password(self):
        connections = RuntimeConnections(self.path)
        result = connections.save({
            "database_url": "mysql://fixture:%20@db.example.test/bot",
            "tron_redis_url": "redis://:%20%09@cache.example.test/0",
        }, include_options=True)
        for key in ("database", "redis"):
            self.assertFalse(result[key]["options"]["password_configured"])
        restarted = RuntimeConnections(self.path)
        self.assertFalse(urlsplit(restarted.database_url).password)
        self.assertNotIn("password", parse_url(restarted.tron_redis_url))

    def test_legacy_redis_scheme_is_accepted_by_the_driver_after_restart(self):
        connections = RuntimeConnections(self.path)
        connections.save({"tron_redis_url": "REDISS://:fixture@[::1]:6380?db=7"})
        restarted = RuntimeConnections(self.path)
        driver = parse_url(restarted.tron_redis_url)
        self.assertEqual((driver["host"], driver["port"], driver["db"]), ("::1", 6380, 7))
        self.assertEqual(driver["connection_class"].__name__, "SSLConnection")

    @override_settings(TRON_REDIS_URL="rediss://cache.example.test/4?socket_connect_timeout=30&socket_timeout=60")
    def test_redis_probe_bounds_and_releases_each_driver_pool_even_on_timeout(self):
        with (
            patch("socket.getaddrinfo", side_effect=AssertionError("探测单测禁止 DNS 查询")) as resolve,
            patch.object(Redis, "ping", autospec=True, side_effect=[True, RedisTimeoutError()]) as ping,
            patch.object(ConnectionPool, "disconnect", autospec=True) as disconnect,
        ):
            self.assertEqual(_redis_status(), "connected")
            with self.assertRaises(RedisTimeoutError):
                _redis_status()
            pools = [entry.args[0].connection_pool for entry in ping.call_args_list]
            self.assertIsNot(pools[0], pools[1])
            for pool in pools:
                options = pool.connection_kwargs
                self.assertEqual(options["db"], 4)
                self.assertEqual(options["socket_connect_timeout"], 1)
                self.assertEqual(options["socket_timeout"], 1)
                self.assertEqual(options["retry"].get_retries(), 0)
                disconnect.assert_any_call(pool)
            resolve.assert_not_called()

    def test_legacy_unrepresentable_credentials_and_ambiguous_hosts_reject_entire_write(self):
        connections = RuntimeConnections(self.path)
        for case, url in enumerate((
            "redis://:fixture%ff@cache.example.test/0",
            "redis://:fixture@cache%2eexample.test/0",
            "redis://:fixture@cache.example.test:/0",
        )):
            with self.subTest(case=case):
                with self.assertRaises(RuntimeConnectionValidationError) as error:
                    connections.save({"database_url": "", "tron_redis_url": url})
                self.assertEqual(set(error.exception.field_errors), {"tron_redis_url"})
                self.assertNotIn("fixture", str(error.exception.field_errors))
                self.assertFalse(self.path.exists())

    def test_unsupported_existing_uri_cannot_be_silently_rewritten(self):
        connections = RuntimeConnections(self.path, tron_redis_dotenv="redis://:fixture%ff@cache.example.test/0")
        self.assertNotIn("options", connections.status(include_options=True)["redis"])
        with self.assertRaises(RuntimeConnectionValidationError):
            connections.save({"redis": {"db": 4}})
        self.assertFalse(self.path.exists())

    def test_mysql_requires_nonblank_account_and_database_name(self):
        connections = RuntimeConnections(self.path)
        for field in ("username", "name"):
            with self.subTest(field=field), self.assertRaises(RuntimeConnectionValidationError):
                connections.save({"database": {
                    "username": "fixture", "name": "bot", "host": "db.example.test", field: "    ",
                }})
            self.assertFalse(self.path.exists())


@override_settings(
    DEBUG=True, BOT_LOCAL_SUPPORT_SETTINGS=True, ALLOWED_HOSTS=["127.0.0.1"], TRON_REDIS_URL="", REDIS_URL="",
)
class ConnectionRequestTests(TestCase):
    def test_duplicate_keys_or_whitespace_cannot_implicitly_clear_or_replace_a_target(self):
        url = "/api/runtime-connections/"
        path = Path(self.enterContext(TemporaryDirectory())) / "connections.json"
        running = RuntimeConnections(path)
        running.save({"tron_redis_url": "rediss://:fixture@cache.example.test/1"})
        original = path.read_bytes()
        self.enterContext(override_settings(RUNTIME_CONNECTIONS=running))
        client = Client(enforce_csrf_checks=True, HTTP_HOST="127.0.0.1:2000", REMOTE_ADDR="127.0.0.1")
        csrf = client.get(url).json()["csrf_token"]
        for index, body in enumerate((
            '{"tron_redis_url":"rediss://:fixture@cache.example.test/2","tron_redis_url":""}',
            '{"redis":{"db":2,"db":3}}',
            '{"tron_redis_url":"   "}',
        )):
            with self.subTest(case=index):
                response = client.patch(url, body, content_type="application/json", HTTP_X_CSRFTOKEN=csrf)
                self.assertNotContains(response, "fixture", status_code=400)
                self.assertEqual(path.read_bytes(), original)
