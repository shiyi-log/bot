import sqlite3
import unittest
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

from bot_deploy.releases import Release
from bot_deploy.runtime import WORKER_RETRY_SECONDS, Runtime, RuntimeFailure
from bot_deploy.state import State
from bot_deploy.supervisor import Supervisor, snapshot

PREVIOUS = Release("0.8.1", "1" * 40, "1" * 64)
CANDIDATE = Release("0.8.2", "2" * 40, "2" * 64)


class FakeSource:
    def __init__(self):
        self.stable = PREVIOUS
        self.downloads = []

    def latest(self):
        return self.stable

    def versions(self):
        return [CANDIDATE, PREVIOUS]

    def materialize(self, release, target):
        target.mkdir()
        self.downloads.append(release.version)


class FakeRuntime:
    def __init__(self, database):
        self.database = database
        self.web_version = None
        self.worker_version = None
        self.fail_health_for = None
        self.migrations = []
        self.needs_migration = True
        self.pending = None

    def install(self, release):
        (release / ".venv").mkdir()

    def requires_migration(self, release, operation):
        assert self.web_version and self.worker_version
        return self.needs_migration

    def migrate(self, release, action):
        assert self.web_version is None and self.worker_version is None
        self.migrations.append((release.name, action))
        with closing(sqlite3.connect(self.database)) as connection, connection:
            if action == "install":
                connection.execute("CREATE TABLE bots (name TEXT PRIMARY KEY)")
            if release.name == self.fail_health_for:
                connection.execute("CREATE TABLE failed_migration (name TEXT)")
                connection.execute("DELETE FROM bots")
                connection.execute("INSERT INTO bots VALUES ('candidate-only')")

    def start_web(self, release, previous=""):
        assert self.web_version is None
        self.web_version = release.name
        self.previous_version = previous
        if release.name == self.fail_health_for:
            raise RuntimeFailure("HTTP 健康检查失败。")

    def prepare_web(self, release, previous):
        assert self.web_version == self.worker_version == previous
        assert self.pending is None
        if release.name == self.fail_health_for:
            raise RuntimeFailure("候选进程未就绪。")
        self.pending = release.name

    def discard_web(self):
        self.pending = None

    def stop_workers(self):
        self.worker_version = None

    def promote_web(self, release):
        assert self.pending == release.name and self.web_version is not None
        self.web_version = self.pending
        self.pending = None

    def recover_web(self, release, previous):
        self.discard_web()
        self.web_version = release.name

    def start_workers(self, release):
        assert self.web_version == release.name and self.worker_version is None
        self.worker_version = release.name

    def stop(self):
        self.web_version = None
        self.worker_version = None


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        working = TemporaryDirectory()
        self.addCleanup(working.cleanup)
        self.enterContext(patch.dict("os.environ", {"BOT_INITIAL_VERSION": ""}))
        self.enterContext(redirect_stdout(StringIO()))
        self.state = State(Path(working.name))
        self.state.initialize()
        self.runtime = FakeRuntime(self.state.database)
        self.source = FakeSource()
        self.supervisor = Supervisor(self.state, self.source, self.runtime)
        self.supervisor.open_current()
        self.add_bot("before-upgrade")
        self.source.stable = CANDIDATE

    def add_bot(self, name):
        with closing(sqlite3.connect(self.state.database)) as connection, connection:
            connection.execute("INSERT INTO bots VALUES (?)", [name])

    def bot_names(self, database=None):
        with closing(sqlite3.connect(database or self.state.database)) as connection:
            return [name for (name,) in connection.execute("SELECT name FROM bots ORDER BY name")]

    def assert_running(self, version):
        self.assertEqual(self.state.current_version(), version)
        self.assertEqual(self.runtime.web_version, version)
        self.assertEqual(self.runtime.worker_version, version)
        self.assertIsNone(self.state.journal())

    def queue_upgrade(self):
        return self.state.enqueue("upgrade", PREVIOUS.version, CANDIDATE.version)

    def test_failed_preflight_does_not_erase_the_previous_asset_source_on_restart(self):
        self.runtime.needs_migration = False
        self.runtime.stop()
        initial = Release("2.6.7", "a" * 40, "b" * 64)
        self.supervisor.prepare(initial)
        self.state.activate(initial.version)
        self.supervisor.open_current()
        self.source.stable = Release("2.6.8", "c" * 40, "d" * 64)
        self.supervisor.process(self.state.enqueue("upgrade", "2.6.7", "2.6.8"))
        self.assert_running("2.6.8")
        self.source.stable = Release("2.6.9", "e" * 40, "f" * 64)
        with patch.object(self.runtime, "requires_migration", side_effect=RuntimeFailure("迁移不兼容。")):
            self.supervisor.process(self.state.enqueue("upgrade", "2.6.8", "2.6.9"))
        self.assertEqual(self.state.job().status, "failed")
        self.runtime.stop()
        self.supervisor.open_current()
        self.assert_running("2.6.8")
        self.assertEqual(self.runtime.previous_version, "2.6.7")

    def test_previous_assets_after_rollback_are_from_the_newer_release(self):
        self.runtime.needs_migration = False
        self.supervisor.process(self.queue_upgrade())
        self.supervisor.process(self.state.enqueue("rollback", CANDIDATE.version, PREVIOUS.version))
        self.supervisor.process(self.state.enqueue("upgrade", PREVIOUS.version, "0.8.3"))
        self.assertEqual(self.state.job().status, "failed")
        self.runtime.stop()
        self.supervisor.open_current()
        self.assert_running(PREVIOUS.version)
        self.assertEqual(self.runtime.previous_version, CANDIDATE.version)

    def test_compatible_upgrade_and_rollback_keep_serving_and_back_up_without_migrations(self):
        self.runtime.needs_migration = False
        with (
            patch.object(self.runtime, "stop", side_effect=AssertionError("中断 HTTP")),
            patch.object(self.state, "write_journal", side_effect=AssertionError("阻止业务请求")),
        ):
            upgrade = self.queue_upgrade()
            self.supervisor.process(upgrade)
            self.assert_running(CANDIDATE.version)
            self.assertEqual(self.state.job().status, "succeeded")
            self.assertEqual(self.bot_names(self.supervisor.backup_path(upgrade)), ["before-upgrade"])

            self.add_bot("after-upgrade")
            rollback = self.state.enqueue("rollback", CANDIDATE.version, PREVIOUS.version)
            self.supervisor.process(rollback)
            self.assert_running(PREVIOUS.version)
            self.assertEqual(self.state.job().status, "succeeded")
            self.assertEqual(self.bot_names(), ["after-upgrade", "before-upgrade"])
            self.assertEqual(self.bot_names(self.supervisor.backup_path(rollback)), self.bot_names())
        self.assertEqual(self.runtime.migrations, [(PREVIOUS.version, "install")])

    def test_failed_warmup_or_snapshot_keeps_original_web_and_workers(self):
        self.runtime.needs_migration = False
        with (
            patch.object(self.runtime, "stop_workers", side_effect=AssertionError("停止后台任务")),
            patch.object(self.runtime, "stop", side_effect=AssertionError("中断 HTTP")),
        ):
            self.runtime.fail_health_for = CANDIDATE.version
            self.supervisor.process(self.queue_upgrade())
            self.assert_running(PREVIOUS.version)
            self.assertEqual(self.state.job().status, "failed")
            self.assertIsNone(self.runtime.pending)

            self.runtime.fail_health_for = None
            with patch("bot_deploy.supervisor.snapshot", side_effect=OSError("disk full")):
                self.supervisor.process(self.queue_upgrade())
            self.assert_running(PREVIOUS.version)
            self.assertEqual(self.state.job().status, "failed")
            self.assertIsNone(self.runtime.pending)

    def test_failed_handoff_never_restores_a_stale_snapshot_over_live_writes(self):
        self.runtime.needs_migration = False
        promote = self.runtime.promote_web

        def fail_after_promotion(release):
            promote(release)
            self.assertEqual(self.state.current_version(), CANDIDATE.version)
            self.add_bot("live-write")
            raise RuntimeFailure("切换后检查失败。")

        with (
            patch.object(self.runtime, "promote_web", side_effect=fail_after_promotion),
            patch("bot_deploy.supervisor.restore", side_effect=AssertionError("覆盖在线写入")),
        ):
            self.supervisor.process(self.queue_upgrade())
        self.assert_running(PREVIOUS.version)
        self.assertEqual(self.state.job().status, "failed")
        self.assertEqual(self.bot_names(), ["before-upgrade", "live-write"])

    def test_failed_pointer_swap_discards_candidate_and_resumes_previous_workers(self):
        self.runtime.needs_migration = False
        with (
            patch.object(self.state, "activate", side_effect=OSError("rename failed")),
            patch.object(self.runtime, "promote_web", side_effect=AssertionError("错误放行新站")),
        ):
            self.supervisor.process(self.queue_upgrade())
        self.assert_running(PREVIOUS.version)
        self.assertEqual(self.state.job().status, "failed")
        self.assertIsNone(self.runtime.pending)

    def interrupted_compatible_switch(self, *, activated=True):
        job = self.queue_upgrade()
        self.state.mark(job, "preparing")
        self.supervisor.prepare(CANDIDATE)
        snapshot(self.state.database, self.supervisor.backup_path(job))
        self.state.mark(job, "switching")
        if activated:
            self.state.activate(job.target_version)
        self.add_bot("live-write")
        self.runtime.stop()

    def test_restart_before_compatible_pointer_change_fails_the_job_without_replaying_it(self):
        self.interrupted_compatible_switch(activated=False)
        self.supervisor.open_current()
        self.assert_running(PREVIOUS.version)
        self.assertEqual(self.state.job().status, "failed")
        self.assertEqual(self.bot_names(), ["before-upgrade", "live-write"])

    def test_restart_after_compatible_pointer_change_completes_without_database_restore(self):
        self.interrupted_compatible_switch()
        self.supervisor.open_current()
        self.assert_running(CANDIDATE.version)
        self.assertEqual(self.state.job().status, "succeeded")
        self.assertEqual(self.bot_names(), ["before-upgrade", "live-write"])

    def test_restart_after_compatible_pointer_change_keeps_writes_if_target_fails(self):
        self.interrupted_compatible_switch()
        self.runtime.fail_health_for = CANDIDATE.version
        self.supervisor.open_current()
        self.assert_running(PREVIOUS.version)
        self.assertEqual(self.state.job().status, "failed")
        self.assertEqual(self.bot_names(), ["before-upgrade", "live-write"])

    def test_preflight_error_keeps_current_site_and_avoids_maintenance(self):
        with (
            patch.object(self.runtime, "requires_migration", side_effect=RuntimeFailure("迁移不兼容。")),
            patch.object(self.runtime, "stop", side_effect=AssertionError("中断 HTTP")),
        ):
            self.supervisor.process(self.queue_upgrade())
        self.assert_running(PREVIOUS.version)
        self.assertEqual(self.state.job().status, "failed")
        self.assertEqual(list(self.state.backups.iterdir()), [])

    def test_upgrade_then_rollback_preserves_writes_made_at_both_versions(self):
        upgrade = self.queue_upgrade()
        self.supervisor.process(upgrade)
        self.assert_running(CANDIDATE.version)
        self.assertEqual(self.state.job().status, "succeeded")
        self.assertEqual(self.bot_names(self.supervisor.backup_path(upgrade)), ["before-upgrade"])

        self.add_bot("after-upgrade")
        rollback = self.state.enqueue("rollback", CANDIDATE.version, PREVIOUS.version)
        self.supervisor.process(rollback)
        self.assert_running(PREVIOUS.version)
        self.assertEqual(self.state.job().status, "succeeded")
        self.assertEqual(self.bot_names(), ["after-upgrade", "before-upgrade"])
        self.assertEqual(self.bot_names(self.supervisor.backup_path(rollback)), self.bot_names())
        self.assertEqual(self.source.downloads, [PREVIOUS.version, CANDIDATE.version])
        self.assertEqual(self.runtime.migrations, [
            (PREVIOUS.version, "install"), (CANDIDATE.version, "upgrade"), (PREVIOUS.version, "rollback"),
        ])

    def test_failed_target_health_restores_source_database_and_starts_old_workers(self):
        self.runtime.fail_health_for = CANDIDATE.version
        self.supervisor.process(self.queue_upgrade())

        self.assert_running(PREVIOUS.version)
        self.assertEqual(self.state.job().status, "failed")
        self.assertIn("HTTP 健康检查失败", self.state.job().message)
        self.assertEqual(self.bot_names(), ["before-upgrade"])
        with closing(sqlite3.connect(self.state.database)) as connection:
            self.assertIsNone(connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'failed_migration'"
            ).fetchone())

    def interrupted_switch(self):
        job = self.queue_upgrade()
        self.state.mark(job, "preparing")
        self.supervisor.prepare(CANDIDATE)
        self.state.mark(job, "switching")
        self.runtime.stop()
        snapshot(self.state.database, self.supervisor.backup_path(job))
        self.state.write_journal({"job_id": job.id})
        self.state.activate(CANDIDATE.version)
        self.add_bot("candidate-only")
        return job

    def test_restart_during_switch_replays_restore_and_clears_journal(self):
        self.interrupted_switch()
        self.supervisor.open_current()

        self.assert_running(PREVIOUS.version)
        self.assertEqual(self.state.job().status, "failed")
        self.assertEqual(self.bot_names(), ["before-upgrade"])

    def test_restart_after_success_but_before_journal_removal_keeps_target_database(self):
        job = self.interrupted_switch()
        self.state.mark(job, "succeeded")
        self.supervisor.open_current()

        self.assert_running(CANDIDATE.version)
        self.assertEqual(self.state.job().status, "succeeded")
        self.assertEqual(self.bot_names(), ["before-upgrade", "candidate-only"])

    def test_restart_after_failure_but_before_journal_removal_keeps_source_database(self):
        job = self.interrupted_switch()
        self.supervisor.restore_source(job)
        self.state.mark(job, "failed", "恢复完成")
        self.runtime.stop()
        self.supervisor.open_current()

        self.assert_running(PREVIOUS.version)
        self.assertEqual(self.state.job().status, "failed")
        self.assertEqual(self.state.job().message, "恢复完成")
        self.assertEqual(self.bot_names(), ["before-upgrade"])

    def test_source_changed_between_confirmation_and_worker_fetch(self):
        job = self.queue_upgrade()
        self.source.stable = PREVIOUS
        self.supervisor.process(job)

        self.assert_running(PREVIOUS.version)
        self.assertEqual(self.state.job().status, "failed")
        self.assertIn("稳定渠道已变化", self.state.job().message)
        self.assertEqual(self.bot_names(), ["before-upgrade"])
        self.assertEqual(list(self.state.backups.iterdir()), [])


class RuntimeWorkerTests(unittest.TestCase):
    def test_external_database_configuration_is_rejected_without_logging_the_url(self):
        password = "synthetic-test-password"
        for options in (
            {"DATABASE_URL": f"mysql://bot:{password}@database.example.test/bot"},
            {"BOT_EXTERNAL_DATABASE_CONFIGURED": "1"},
        ):
            with self.subTest(source=next(iter(options))), patch.dict("os.environ", options, clear=True):
                with self.assertRaisesRegex(RuntimeFailure, "托管在线升级使用 SQLite") as result:
                    Runtime(Path("/bot/data/db.sqlite3"))

                self.assertNotIn(password, str(result.exception))

    def test_disabled_network_never_starts_background_commands(self):
        for network_settings in ({}, {"ENABLE_TRON_NETWORK": "0"}):
            with (
                self.subTest(network_settings=network_settings),
                patch.dict("os.environ", {**network_settings, "REDIS_URL": "redis://cache/0"}, clear=True),
                patch.object(Runtime, "manage") as manage,
                patch.object(Runtime, "spawn") as spawn,
                redirect_stdout(StringIO()) as output,
            ):
                runtime = Runtime(Path("/bot/data/db.sqlite3"))
                runtime.start_workers(Path("/bot/releases/0.8.1"))
                runtime.maintain_workers()

                manage.assert_not_called()
                spawn.assert_not_called()
                self.assertEqual(output.getvalue().count("tron.scan_disabled"), 1)
                self.assertIn("TRON 网络未启用", output.getvalue())
                self.assertIn("ENABLE_TRON_NETWORK=1", output.getvalue())
                self.assertIn("重新创建容器", output.getvalue())

    def test_warm_tron_addresses_before_starting_workers_even_with_network_disabled(self):
        with TemporaryDirectory() as working:
            release = Path(working)
            command = release / "botcore/management/commands/warm_tron_address_cache.py"
            command.parent.mkdir(parents=True)
            command.touch()
            for enable_tron_network, redis_url in (("0", "redis://cache/0"), ("1", "redis://cache/0"), ("1", "")):
                with (
                    self.subTest(enable_tron_network=enable_tron_network, redis_configured=bool(redis_url)),
                    patch.dict("os.environ", {
                        "ENABLE_TELEGRAM_NETWORK": "0", "ENABLE_TRON_NETWORK": enable_tron_network,
                        "REDIS_URL": redis_url,
                    }),
                ):
                    runtime = Runtime(Path("/bot/data/db.sqlite3"))
                    execution = Mock()
                    execution.manage.return_value = 0
                    with (
                        patch.object(runtime, "manage", execution.manage),
                        patch.object(runtime, "spawn", execution.spawn),
                        redirect_stdout(StringIO()) as output,
                    ):
                        runtime.start_workers(release)
                    expected = [call.manage(release, "warm_tron_address_cache")] if redis_url else []
                    if enable_tron_network == "1":
                        expected.extend([
                            call.spawn(release, "manage.py", "monitor_tron"),
                            call.spawn(release, "manage.py", "scan_tron_blocks"),
                        ])
                        self.assertNotIn("tron.scan_disabled", output.getvalue())
                    self.assertEqual(execution.mock_calls, expected)

    def test_warm_tron_addresses_failure_still_starts_scanner(self):
        with (
            TemporaryDirectory() as working,
            patch.dict("os.environ", {
                "ENABLE_TELEGRAM_NETWORK": "0", "ENABLE_TRON_NETWORK": "1", "REDIS_URL": "redis://cache/0",
            }),
            patch.object(Runtime, "spawn") as spawn,
            redirect_stdout(StringIO()) as output,
        ):
            release = Path(working)
            command = release / "botcore/management/commands/warm_tron_address_cache.py"
            command.parent.mkdir(parents=True)
            command.touch()
            runtime = Runtime(Path("/bot/data/db.sqlite3"))
            with patch.object(runtime, "manage", side_effect=RuntimeFailure("synthetic sensitive details")):
                runtime.start_workers(release)
        spawn.assert_called_with(release, "manage.py", "scan_tron_blocks")
        self.assertIn("缓存预热失败", output.getvalue())
        self.assertNotIn("synthetic sensitive details", output.getvalue())

    def test_telegram_network_starts_workers_only_when_the_release_supports_them(self):
        worker = Mock()
        worker.poll.return_value = None
        with (
            TemporaryDirectory() as working,
            patch.dict("os.environ", {"ENABLE_TELEGRAM_NETWORK": "1", "ENABLE_TRON_NETWORK": "0"}),
            patch.object(Runtime, "spawn", return_value=worker) as spawn,
        ):
            release = Path(working)
            runtime = Runtime(Path("/bot/data/db.sqlite3"))
            runtime.start_workers(release)
            self.assertEqual(runtime.worker_commands, ["run_bot"])
            spawn.assert_called_once_with(release, "manage.py", "run_bot")

            commands = release / "botcore/management/commands"
            commands.mkdir(parents=True)
            (commands / "deliver_tron_notifications.py").touch()
            (commands / "process_private_messages.py").touch()
            runtime.start_workers(release)
            self.assertEqual(runtime.worker_commands, ["run_bot", "deliver_tron_notifications", "process_private_messages"])
            self.assertEqual(spawn.call_count, 3)
            spawn.assert_any_call(release, "manage.py", "deliver_tron_notifications")
            spawn.assert_called_with(release, "manage.py", "process_private_messages")

    def test_freeze_sources_require_supported_release_and_at_least_one_configured_network(self):
        with TemporaryDirectory() as working, patch.dict("os.environ", {}, clear=True):
            release = Path(working)
            runtime = Runtime(release / "data/db.sqlite3")
            runtime.env["ENABLE_TELEGRAM_ACCOUNT_NETWORK"] = "1"
            self.assertNotIn("monitor_freeze_sources", runtime._worker_commands(release))
            command = release / "botcore/management/commands/monitor_freeze_sources.py"
            command.parent.mkdir(parents=True)
            command.touch()
            self.assertEqual(runtime._worker_commands(release), ["monitor_freeze_sources"])
            runtime.env.update(ENABLE_TELEGRAM_ACCOUNT_NETWORK="0", ENABLE_TRON_NETWORK="1")
            self.assertNotIn("monitor_freeze_sources", runtime._worker_commands(release))
            runtime.env["TRON_PENDING_API_URL"] = "https://node.example.test"
            self.assertIn("monitor_freeze_sources", runtime._worker_commands(release))

    def test_unconfigured_freeze_worker_stays_stopped_until_environment_changes(self):
        with (
            TemporaryDirectory() as working,
            patch.dict("os.environ", {}, clear=True),
            patch.object(Runtime, "spawn") as spawn,
            patch("bot_deploy.runtime.monotonic", return_value=0) as clock,
            redirect_stdout(StringIO()),
        ):
            runtime = Runtime(Path(working) / "data/db.sqlite3")
            runtime.worker_release = Path(working)
            runtime.worker_commands = ["monitor_freeze_sources", "monitor_tron"]
            failed = Mock()
            failed.poll.return_value = 78
            runtime.workers["monitor_freeze_sources"] = failed
            spawn.return_value.poll.return_value = None
            runtime.maintain_workers()
            clock.return_value = WORKER_RETRY_SECONDS * 2
            runtime.maintain_workers()
            spawn.assert_called_once_with(Path(working), "manage.py", "monitor_tron")
            self.assertEqual(runtime.worker_commands, ["monitor_tron"])

    def test_bark_worker_requires_its_own_flag_and_a_supported_release(self):
        with (
            TemporaryDirectory() as working,
            patch.dict("os.environ", {}, clear=True),
            patch.object(Runtime, "spawn") as spawn,
            redirect_stdout(StringIO()),
        ):
            release = Path(working)
            runtime = Runtime(release / "data/db.sqlite3")
            runtime.env["ENABLE_BARK_NETWORK"] = "1"
            runtime.start_workers(release)
            spawn.assert_not_called()

            command = release / "botcore/management/commands/deliver_bark_notifications.py"
            command.parent.mkdir(parents=True)
            command.touch()
            del runtime.env["ENABLE_BARK_NETWORK"]
            runtime.env["ENABLE_TELEGRAM_ACCOUNT_NETWORK"] = "1"
            runtime.start_workers(release)
            spawn.assert_not_called()
            runtime.env.update(ENABLE_BARK_NETWORK="1", ENABLE_TELEGRAM_ACCOUNT_NETWORK="0")
            runtime.start_workers(release)
            self.assertEqual(runtime.worker_commands, ["deliver_bark_notifications"])
            spawn.assert_called_once_with(release, "manage.py", "deliver_bark_notifications")

    def test_exited_worker_restarts_after_delay_without_touching_healthy_siblings(self):
        release = Path("/bot/releases/0.8.1")
        monitor = Mock()
        monitor.poll.return_value = 1
        scanner = Mock()
        scanner.poll.return_value = None
        with (
            patch.dict("os.environ", {"ENABLE_TELEGRAM_NETWORK": "0", "ENABLE_TRON_NETWORK": "1"}),
            patch.object(Runtime, "spawn", side_effect=[monitor, scanner, Mock()]) as spawn,
            patch("bot_deploy.runtime.monotonic", return_value=0) as clock,
            redirect_stdout(StringIO()),
        ):
            runtime = Runtime(Path("/bot/data/db.sqlite3"))
            runtime.start_workers(release)
            runtime.maintain_workers()
            self.assertEqual(spawn.call_count, 2)
            clock.return_value = WORKER_RETRY_SECONDS
            runtime.maintain_workers()
        self.assertEqual(spawn.call_count, 3)
        spawn.assert_called_with(release, "manage.py", "monitor_tron")

    def test_scanner_respawn_does_not_force_catch_up(self):
        release = Path("/bot/releases/0.8.1")
        monitor = Mock(pid=1)
        monitor.poll.return_value = None
        first_scanner = Mock(pid=2)
        first_scanner.poll.return_value = 1
        with (
            patch.dict("os.environ", {"ENABLE_TRON_NETWORK": "1"}, clear=True),
            patch("bot_deploy.runtime.subprocess.Popen", side_effect=[
                monitor, OSError("synthetic spawn failure"), first_scanner, Mock(pid=3), Mock(pid=4), Mock(pid=5),
            ]) as spawn,
            patch("bot_deploy.runtime.os.killpg"),
            patch("bot_deploy.runtime.monotonic", return_value=0) as clock,
            redirect_stdout(StringIO()),
        ):
            runtime = Runtime(Path("/bot/data/db.sqlite3"))
            runtime.start_workers(release)
            runtime.maintain_workers()
            self.assertEqual(spawn.call_count, 2)

            clock.return_value = WORKER_RETRY_SECONDS
            runtime.maintain_workers()
            runtime.maintain_workers()
            self.assertEqual(spawn.call_count, 3)

            clock.return_value = WORKER_RETRY_SECONDS * 2
            runtime.maintain_workers()
            self.assertEqual(spawn.call_count, 4)

            runtime.stop()
            runtime.start_workers(release)

        self.assertEqual([
            (started.args[0][-1], started.kwargs["env"].get("BOT_TRON_SCAN_RESUME_ONLY"))
            for started in spawn.call_args_list
        ], [
            ("monitor_tron", None),
            ("scan_tron_blocks", None),
            ("scan_tron_blocks", None),
            ("scan_tron_blocks", None),
            ("monitor_tron", None),
            ("scan_tron_blocks", None),
        ])
