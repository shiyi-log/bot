from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from botcore.local_process_lock import fcntl, local_database_process_lock
from config.database_identity import database_identity


MYSQL = {"ENGINE": "django.db.backends.mysql", "NAME": "telegram_bot", "HOST": "db.example.test"}


class DatabaseIdentityTests(TestCase):
    def test_sqlite_uses_same_canonical_path_bytes_as_before(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "bot.sqlite3"
            database.touch()
            alias = Path(directory) / "alias.sqlite3"
            alias.symlink_to(database)
            self.assertEqual(database_identity({"NAME": alias}), bytes(database.resolve()))

    def test_mysql_scope_uses_host_port_and_schema_without_credentials(self):
        identity = database_identity(MYSQL)
        self.assertEqual(identity, database_identity({
            **MYSQL, "USER": "test-reader", "PASSWORD": "synthetic-secret",
            "HOST": "DB.EXAMPLE.TEST.", "PORT": "3306",
        }))
        for override in ({"HOST": "other.example.test"}, {"PORT": 3307}, {"NAME": "other"}):
            with self.subTest(override=override):
                self.assertNotEqual(identity, database_identity({**MYSQL, **override}))

    @skipUnless(fcntl is not None, "本地进程锁需要 Unix 文件锁")
    def test_mysql_workers_share_lock_for_same_endpoint_and_schema(self):
        config = SimpleNamespace(DATABASES={"default": MYSQL.copy()})
        stop = Event()
        wait = Mock(side_effect=stop.set)
        with TemporaryDirectory() as directory, patch("botcore.local_process_lock.settings", config), patch(
            "botcore.local_process_lock._LOCK_DIRECTORY", Path(directory),
        ):
            with local_database_process_lock("polling", Event(), Mock()) as holder:
                self.assertTrue(holder)
                config.DATABASES["default"]["USER"] = "another-user"
                with local_database_process_lock("polling", stop, wait) as acquired:
                    self.assertFalse(acquired)
                wait.assert_called_once_with()

                config.DATABASES["default"]["NAME"] = "another_schema"
                with local_database_process_lock("polling", Event(), Mock()) as acquired:
                    self.assertTrue(acquired)
