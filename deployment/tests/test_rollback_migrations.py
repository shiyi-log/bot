import json
import os
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from subprocess import CompletedProcess
from unittest import skipUnless
from unittest.mock import patch

from bot_deploy.migrations import main as migration_check
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.test import SimpleTestCase, TestCase

from . import docker_smoke


@skipUnless(connection.vendor == "sqlite", "托管版本切换仅支持 SQLite。")
class RollbackMigrationTests(TestCase):
    def test_rollback_requires_all_applied_bot_migrations(self):
        load_disk = MigrationLoader.load_disk

        def load_baseline(loader):
            # 用本地迁移文件模拟不同旧版本缺少的迁移，离线测试无需历史 Git 标签。
            load_disk(loader)
            for app, name in list(loader.disk_migrations):
                if app == "botcore" and name >= missing_from:
                    del loader.disk_migrations[app, name]

        with patch.dict(os.environ, SQLITE_NAME=str(connection.settings_dict["NAME"])):
            self.assertEqual(migration_check("rollback"), 0)
            for missing_from in ("0026", "0028", "0029", "0030", "0031", "0032", "0033",
                                 "0034", "0035", "0036", "0037", "0038", "0039", "0040", "0041", "0042", "0043",
                                 "0044", "0045", "0046", "0047", "0048", "0049", "0050", "0051", "0052"):
                with self.subTest(missing_from=missing_from), patch.object(MigrationLoader, "load_disk", load_baseline):
                    self.assertEqual(migration_check("rollback"), 2)
            self.assertEqual(migration_check("rollback"), 0)


class SmokeScenarioTests(SimpleTestCase):
    def test_candidate_must_match_the_committed_version(self):
        with (
            patch.object(docker_smoke.subprocess, "check_output", side_effect=[
                "a" * 40, '[project]\nversion = "1.3.0"',
            ]),
            patch.object(docker_smoke, "candidate_release") as synthetic,
            self.assertRaisesMessage(RuntimeError, "与冒烟候选 2.5.0 不一致"),
        ):
            docker_smoke.smoke_candidate(Path("tmp"), Path("fixture"), Path("dist"), {})
        synthetic.assert_not_called()

    def test_browser_round_trip_stays_on_the_new_schema(self):
        versions = []

        def release(temporary, fixture, dist, version, **options):
            (fixture / version).mkdir()
            return {"version": version, "revision": "a" * 40}

        def run(command, **options):
            self.assertEqual(options["env"]["ENABLE_PRIVATE_NOTICE_NETWORK"], "0")
            self.assertEqual(options["env"]["ENABLE_PRICE_888_NETWORK"], "0")
            self.assertEqual(options["env"]["ENABLE_AWS_LIGHTSAIL_NETWORK"], "0")
            if "shell" in command and command[-2] == "-c":
                compile(command[-1], "<smoke-shell>", "exec")
            if command[0] == "node":
                original, target, scenario = command[-3:]
                self.assertEqual(options["env"]["BOT_SMOKE_REVIEW_BOT"], "7")
                self.assertEqual(options["env"]["BOT_SMOKE_REVIEW_ORDER"], "RCL42")
                versions.append((original, target, scenario))
                catalog = json.loads((fixture_root / "versions.json").read_text())
                available = [row["version"] for row in catalog["versions"]]
                self.assertIn(original, available)
                self.assertIn(target, available)
                if scenario != "incompatible":
                    self.assertEqual(available[0], target)
            return CompletedProcess(command, 0, stdout="7 42\n")

        def candidate(temporary, fixture, dist, env):
            nonlocal fixture_root
            fixture_root = fixture
            return release(temporary, fixture, dist, docker_smoke.CANDIDATE)

        fixture_root = None
        with (
            patch.dict(os.environ, ENABLE_PRIVATE_NOTICE_NETWORK="1", ENABLE_PRICE_888_NETWORK="1", ENABLE_AWS_LIGHTSAIL_NETWORK="1"),
            patch.object(docker_smoke, "tagged_release", release),
            patch.object(docker_smoke, "candidate_release", release),
            patch.object(docker_smoke, "smoke_candidate", candidate),
            patch.object(docker_smoke, "wait_for_version"),
            patch.object(docker_smoke.subprocess, "run", run),
            redirect_stdout(StringIO()),
        ):
            docker_smoke.smoke(2002, Path("dist"), "")

        self.assertEqual(versions, [
            ("1.3.0", "2.5.0", "upgrade"),
            ("2.5.0", "2.5.1", "switch"),
            ("2.5.0", "1.3.0", "incompatible"),
            ("2.5.0", "2.4.0", "incompatible"),
            ("2.5.0", "2.3.0", "incompatible"),
            ("2.5.0", "2.2.0", "incompatible"),
            ("2.5.0", "2.1.0", "incompatible"),
            ("2.5.0", "2.0.0", "incompatible"),
            ("2.5.0", "1.9.0", "incompatible"),
            ("2.5.0", "1.8.0", "incompatible"),
            ("2.5.0", "1.7.0", "incompatible"),
            ("2.5.0", "1.6.0", "incompatible"),
            ("2.5.0", "1.5.1", "incompatible"),
            ("2.5.0", "1.5.0", "incompatible"),
            ("2.5.0", "1.4.0", "incompatible"),
            ("2.5.0", "1.2.0", "incompatible"),
            ("2.5.0", "1.1.0", "incompatible"),
            ("2.5.0", "1.0.2", "incompatible"),
            ("2.5.0", "1.0.0", "incompatible"),
            ("2.5.0", "0.8.1", "incompatible"),
            ("2.5.0", "2.5.2", "corrupt"),
            ("2.5.0", "2.5.3", "migration"),
        ])
