from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from botcore.runtime_logging.django import ExceptionReporterFilter
from config.database import database_settings


class DatabaseSettingsTests(SimpleTestCase):
    def test_sqlite_is_default_and_keeps_custom_path(self):
        base_dir = Path("/test/bot")
        self.assertEqual(database_settings(base_dir, "local.sqlite3", " "), {
            "ENGINE": "django.db.backends.sqlite3", "NAME": base_dir / "local.sqlite3",
        })

    def test_mysql_decodes_credentials_and_accepts_ipv6(self):
        config = database_settings(
            Path("/test/bot"), "unused.sqlite3", "mysql://bot%40local:p%3Ass%23word@[::1]:3307/bot_test",
        )
        self.assertEqual(config["ENGINE"], "django.db.backends.mysql")
        self.assertEqual(config["NAME"], "bot_test")
        self.assertEqual(config["USER"], "bot@local")
        self.assertEqual(config["PASSWORD"], "p:ss#word")
        self.assertEqual(config["HOST"], "::1")
        self.assertEqual(config["PORT"], "3307")
        self.assertEqual(config["OPTIONS"]["charset"], "utf8mb4")
        self.assertEqual(config["OPTIONS"]["isolation_level"], "read committed")

    def test_mysql_default_port(self):
        config = database_settings(Path("/test/bot"), "unused.sqlite3", "mysql://bot@localhost/bot")
        self.assertEqual(config["PORT"], "3306")

    def test_invalid_database_urls_fail_without_revealing_credentials(self):
        for url in (
            "postgresql://bot:test-secret@localhost/bot",
            "mysql://bot:test-secret@localhost:wrong/bot",
            "mysql://bot:test-secret@localhost:0/bot",
            "mysql://bot:test-secret@localhost/",
            "mysql://bot:test-secret@localhost/bot%2Fother",
            "mysql://bot:test-secret@localhost/bot?ssl_mode=disabled",
        ):
            with self.subTest(scheme=url.split(":", 1)[0]):
                with self.assertRaises(ImproperlyConfigured) as result:
                    database_settings(Path("/test/bot"), "unused.sqlite3", url)
                self.assertNotIn("test-secret", str(result.exception))

    def test_exception_reporter_redacts_the_url_and_database_password(self):
        reporter = ExceptionReporterFilter()
        self.assertEqual(
            reporter.cleanse_setting("DATABASE_URL", "mysql://bot:test-secret@localhost/bot"),
            reporter.cleansed_substitute,
        )
        databases = {"default": {"ENGINE": "django.db.backends.mysql", "PASSWORD": "test-secret"}}
        safe = reporter.cleanse_setting("DATABASES", databases)
        self.assertEqual(safe["default"]["PASSWORD"], reporter.cleansed_substitute)
