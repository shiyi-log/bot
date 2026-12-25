import json
import shutil
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from django.test import SimpleTestCase

from config.runtime_connections import (
    RuntimeConnections,
    RuntimeConnectionReadOnly,
    RuntimeConnectionStorageError,
    RuntimeConnectionValidationError,
    runtime_connections_path,
)


MYSQL = "mysql://bot:fixture%40password@database.example.test:3306/bot"
REDIS = "rediss://bot:fixture%23password@[::1]:6379/5"
DOTENV_MYSQL = "mysql://bot:dotenv-only@database.example.test/bot"
DOTENV_REDIS = "redis://:dotenv-only@redis.example.test:6379/3"
FALLBACK_REDIS = "redis://:fallback-only@cache.example.test:6379/2"


class RuntimeConnectionStorageTests(SimpleTestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.base_dir = Path(directory)
        self.path = self.base_dir / ".runtime-connections.json"

    def test_startup_uses_new_file_only_in_new_instance(self):
        running = RuntimeConnections(self.path, database_dotenv=DOTENV_MYSQL, tron_redis_dotenv=DOTENV_REDIS)
        self.assertEqual(running.database_url, DOTENV_MYSQL)
        self.assertEqual(running.tron_redis_url, DOTENV_REDIS)
        self.assertEqual(running.status()["database"]["source"], "settings")
        self.assertTrue(running.status()["redis"]["editable"])

        result = running.save({"database_url": MYSQL, "tron_redis_url": REDIS})
        self.assertTrue(result["restart_required"])
        self.assertEqual(running.database_url, DOTENV_MYSQL)
        self.assertEqual(running.tron_redis_url, DOTENV_REDIS)
        self.assertNotIn("password", repr(result))
        self.assertNotIn("dotenv-only", repr(running))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.with_name(f"{self.path.name}.lock").stat().st_mode), 0o600)

        restarted = RuntimeConnections(self.path, database_dotenv=DOTENV_MYSQL, tron_redis_dotenv=DOTENV_REDIS)
        self.assertEqual(restarted.database_url, MYSQL)
        self.assertEqual(restarted.tron_redis_url, REDIS)
        self.assertFalse(restarted.status()["restart_required"])

    def test_clear_keeps_an_explicit_override_and_uses_cache_as_redis_fallback(self):
        running = RuntimeConnections(
            self.path, database_dotenv=DOTENV_MYSQL, tron_redis_dotenv=DOTENV_REDIS, redis_fallback=FALLBACK_REDIS,
        )
        result = running.save({"database_url": "", "tron_redis_url": ""})
        self.assertTrue(result["restart_required"])
        self.assertFalse(result["database"]["configured"])
        self.assertTrue(result["redis"]["configured"])
        self.assertEqual(json.loads(self.path.read_text()), {"database_url": "", "tron_redis_url": ""})
        restarted = RuntimeConnections(
            self.path, database_dotenv=DOTENV_MYSQL, tron_redis_dotenv=DOTENV_REDIS, redis_fallback=FALLBACK_REDIS,
        )
        self.assertEqual(restarted.database_url, "")
        self.assertEqual(restarted.tron_redis_url, FALLBACK_REDIS)
        self.assertFalse(restarted.status()["restart_required"])

    def test_outer_environment_has_priority_and_rejects_mixed_writes(self):
        RuntimeConnections(self.path).save({"database_url": MYSQL})
        running = RuntimeConnections(self.path, database_env="", tron_redis_env=REDIS)
        self.assertEqual(running.database_url, "")
        self.assertEqual(running.tron_redis_url, REDIS)
        self.assertEqual(running.status()["database"], {
            "configured": False, "source": "environment", "editable": False,
        })
        with self.assertRaises(RuntimeConnectionReadOnly) as raised:
            running.save({"database_url": DOTENV_MYSQL, "tron_redis_url": ""})
        self.assertEqual(raised.exception.fields, ("database_url", "tron_redis_url"))
        self.assertEqual(json.loads(self.path.read_text()), {"database_url": MYSQL})

    def test_default_source_and_redis_fallback_remain_editable(self):
        running = RuntimeConnections(self.path, tron_redis_env="", redis_fallback=FALLBACK_REDIS)
        self.assertEqual(running.status()["database"], {
            "configured": False, "source": "default", "editable": True,
        })
        self.assertEqual(running.status()["redis"], {
            "configured": True, "source": "environment", "editable": True,
        })
        result = running.save({"tron_redis_url": "redis://:new-fixture@redis.example.test?db=7"})
        self.assertTrue(result["restart_required"])
        self.assertEqual(result["redis"]["source"], "settings")

    def test_parallel_partial_writes_preserve_both_fields(self):
        ready = Barrier(2)

        def save(payload):
            connections = RuntimeConnections(self.path)
            ready.wait(timeout=5)
            return connections.save(payload)

        with ThreadPoolExecutor(max_workers=2) as executor:
            sql = executor.submit(save, {"database_url": MYSQL})
            redis = executor.submit(save, {"tron_redis_url": REDIS})
            self.assertTrue(sql.result(timeout=5)["restart_required"])
            self.assertTrue(redis.result(timeout=5)["restart_required"])
        restarted = RuntimeConnections(self.path)
        self.assertEqual(restarted.database_url, MYSQL)
        self.assertEqual(restarted.tron_redis_url, REDIS)

    def test_invalid_urls_are_rejected_together_without_revealing_input(self):
        running = RuntimeConnections(self.path)
        with self.assertRaises(RuntimeConnectionValidationError) as raised:
            running.save({
                "database_url": "postgres://bot:fixture-secret@db.example.test/bot",
                "tron_redis_url": "redis://bot:fixture-secret@db.example.test/3?db=2",
            })
        self.assertEqual(set(raised.exception.field_errors), {"database_url", "tron_redis_url"})
        self.assertNotIn("fixture-secret", repr(raised.exception.field_errors))
        with self.assertRaises(RuntimeConnectionValidationError) as invalid_encoding:
            running.save({"tron_redis_url": "redis://:\ud800@cache.example.test/0"})
        self.assertIn("tron_redis_url", invalid_encoding.exception.field_errors)
        self.assertFalse(self.path.exists())

    def test_failed_replace_preserves_the_previous_file_and_removes_temporary_credentials(self):
        running = RuntimeConnections(self.path)
        running.save({"database_url": MYSQL})
        with patch("config.runtime_connections.os.replace", side_effect=OSError("fixture-secret")):
            with self.assertRaises(RuntimeConnectionStorageError) as raised:
                running.save({"tron_redis_url": REDIS})
        self.assertNotIn("fixture-secret", str(raised.exception))
        self.assertEqual(json.loads(self.path.read_text()), {"database_url": MYSQL})
        self.assertEqual(list(self.base_dir.glob("*.tmp")), [])

    def test_refuses_broad_permissions_and_malformed_file(self):
        self.path.write_text('{"password": "fixture-secret"}')
        for mode in (0o644, 0o600):
            with self.subTest(mode=mode):
                self.path.chmod(mode)
                with self.assertRaises(RuntimeConnectionStorageError) as raised:
                    RuntimeConnections(self.path)
                self.assertNotIn("fixture-secret", str(raised.exception))

    def test_managed_and_dotenv_disabled_only_use_environment(self):
        for environment in ({"BOT_DEPLOY_ROOT": "/data"}, {"PYTHON_DOTENV_DISABLED": "yes"}):
            with self.subTest(environment=environment):
                path = runtime_connections_path(self.base_dir, environment)
                self.assertIsNone(path)
                running = RuntimeConnections(path, tron_redis_env=REDIS)
                self.assertFalse(running.enabled)
                self.assertFalse(running.status()["redis"]["editable"])
                self.assertEqual(running.tron_redis_url, REDIS)
                with self.assertRaises(RuntimeConnectionReadOnly):
                    running.save({"database_url": MYSQL})
        self.assertFalse(self.path.exists())

    def test_dotenv_settings_stay_editable_in_inherited_process_environment(self):
        project_root = Path(__file__).resolve().parents[2]
        isolated_settings = self.base_dir / "config" / "settings.py"
        isolated_settings.parent.mkdir()
        shutil.copyfile(project_root / "config" / "settings.py", isolated_settings)
        (self.base_dir / ".env").write_text(f"DATABASE_URL={MYSQL}\nTRON_REDIS_URL={REDIS}\n")
        probe = self.base_dir / "probe.py"
        probe.write_text(
            "import os, runpy, subprocess, sys\n"
            "from pathlib import Path\n"
            "config = runpy.run_path(str(Path(__file__).parent / 'config/settings.py'))\n"
            "for label in ('database', 'redis'):\n"
            "    connection = config['RUNTIME_CONNECTIONS'].status()[label]\n"
            "    assert connection == {'configured': True, 'source': 'settings', 'editable': True}\n"
            "assert 'DATABASE_URL' not in os.environ\n"
            "assert 'TRON_REDIS_URL' not in os.environ\n"
            "assert 'REDIS_URL' in os.environ\n"
            "if len(sys.argv) == 1:\n"
            "    subprocess.run([sys.executable, __file__, 'child'], check=True)\n"
        )
        subprocess.run(
            [sys.executable, str(probe)],
            env={
                "PYTHONPATH": str(project_root),
                "REDIS_URL": FALLBACK_REDIS,
                "SECRET_KEY": "offline-runtime-settings-signing-fixture",
                "CONFIG_ENCRYPTION_KEY": "offline-runtime-settings-encryption-fixture",
            },
            check=True,
            timeout=10,
        )
