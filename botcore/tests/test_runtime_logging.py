import os
import shutil
import subprocess
import sys
import traceback
from contextlib import contextmanager
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch
from urllib.error import HTTPError

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError
from django.test import TestCase as DjangoTestCase

from botcore.models import BotSettings
from botcore.runtime_logging import RuntimeWarningLimiter, format_runtime_event, runtime_error_fields


class RuntimeEventTests(TestCase):
    def test_console_escapes_external_display_fields_and_messages(self):
        event = format_runtime_event(
            "botcore.telegram", "INFO", "bot.started", "机器人启动成功。\n",
            bot_id=4, name="示例机器人\n\x1b[31m\u2028\u0085", username="@example_bot",
        )

        self.assertRegex(event, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{4} INFO botcore\.telegram bot\.started ")
        self.assertIn(r'name="示例机器人\n\u001b[31m\u2028\u0085"', event)
        self.assertIn(r"username=@example_bot 机器人启动成功。\n", event)
        self.assertEqual(event.splitlines(), [event])

    def test_error_fields_omit_urls_response_bodies_and_credentials(self):
        error = HTTPError("https://example.test/synthetic-key", 401, "synthetic-upstream-body", None, None)

        self.assertEqual(runtime_error_fields(error), {"error_type": "HTTPError", "http_status": 401})
        self.assertEqual(runtime_error_fields(RuntimeError("synthetic detail")), {"error_type": "RuntimeError"})

    def test_retry_warning_is_limited_by_operation_and_local_object(self):
        limiter = RuntimeWarningLimiter(interval=60)

        with patch("botcore.runtime_logging.rate_limit.time.monotonic", side_effect=[0, 5, 6, 7, 59, 60]):
            self.assertTrue(limiter.permits("poll", 1, 429))
            self.assertFalse(limiter.permits("poll", 1, 429))
            self.assertTrue(limiter.permits("poll", 1, 401))
            self.assertTrue(limiter.permits("poll", 2, 429))
            self.assertFalse(limiter.permits("poll", 1, 429))
            self.assertTrue(limiter.permits("poll", 1, 429))


class LauncherLoggingTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / "scripts").mkdir()
        (root / "frontend").mkdir()
        (root / ".venv" / "bin").mkdir(parents=True)
        (root / "pyproject.toml").write_text('[project]\nversion = "9.8.7"\n', encoding="utf-8")
        bin_dir = root / "bin"
        bin_dir.mkdir()
        project = Path(__file__).resolve().parents[2]
        self.script = root / "scripts" / "start-dev.sh"
        self.entry_point = root / "run.py"
        shutil.copyfile(project / "scripts" / "start-dev.sh", self.script)
        shutil.copyfile(project / "run.py", self.entry_point)
        (root / "botcore").symlink_to(project / "botcore", target_is_directory=True)
        self.env = {
            "PATH": f"{bin_dir}{os.pathsep}{os.defpath}",
            "BACKEND_PORT": "2001",
            "FRONTEND_PORT": "2000",
            "BACKEND_HOST": "0.0.0.0",
            "CLEANUP_TRACE": str(root / "cleanup-trace"),
            "ENABLE_TELEGRAM_NETWORK": "0",
            "ENABLE_TELEGRAM_ACCOUNT_NETWORK": "0",
            "ENABLE_TRON_NETWORK": "0",
            "PYTHON_DOTENV_DISABLED": "1",
            "SQLITE_NAME": str(root / "test.sqlite3"),
            "TZ": "Asia/Shanghai",
        }
        self._fake_executable(bin_dir / "lsof", '[[ "$2" == -iTCP:2001 ]]')
        self._fake_executable(bin_dir / "pnpm", '''
printf 'native Vite proxy=%s %s\n' "$BOT_DEV_BACKEND_URL" "$*"
for i in {1..30}; do
  if [[ -f "$CLEANUP_TRACE.ready" ]] &&
    { [[ "${EXPECT_BOT:-0}" == 0 ]] || [[ -f "$CLEANUP_TRACE.bot-ready" ]]; } &&
    { [[ "${EXPECT_SCANNER:-0}" == 0 ]] || [[ -f "$CLEANUP_TRACE.scanner-ready" ]]; }; then
    break
  fi
  sleep 0.1
done
sleep "${VITE_EXIT_DELAY:-0}"
exit 7
''')
        self._fake_executable(root / ".venv" / "bin" / "python", '''
case "$3" in
  migrate) echo 'native Django migration'; exit "${MIGRATION_STATUS:-0}" ;;
  warm_tron_address_cache)
    echo 'native TRON address cache warmup'
    exit "${WARMUP_STATUS:-0}"
    ;;
  runserver)
    printf 'native Django bind=%s\n' "$4"
    printf 'native Django local_support=%s\n' "$BOT_LOCAL_SUPPORT_SETTINGS"
    trap 'echo django-stopped >> "$CLEANUP_TRACE"; exit' TERM
    touch "$CLEANUP_TRACE.ready"
    for i in {1..70}; do sleep 0.1; done
    ;;
  run_bot)
    printf 'native Telegram network=%s %s\n' "$ENABLE_TELEGRAM_NETWORK" "$*"
    trap 'touch "$CLEANUP_TRACE.bot-stopped"; exit' TERM
    touch "$CLEANUP_TRACE.bot-ready"
    for i in {1..70}; do sleep 0.1; done
    ;;
  scan_tron_blocks)
    [[ "$ENABLE_TRON_NETWORK" == 1 ]] || exit 0
    printf 'native TRON scanner %s\n' "$*"
    trap 'touch "$CLEANUP_TRACE.scanner-stopped"; exit' TERM
    touch "$CLEANUP_TRACE.scanner-ready"
    if [[ -n "${SCANNER_STATUS:-}" ]]; then exit "$SCANNER_STATUS"; fi
    for i in {1..70}; do sleep 0.1; done
    ;;
esac
''')

    def _fake_executable(self, path: Path, body: str) -> None:
        path.write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    def _launch(self, *arguments: str, through_python: bool = False) -> subprocess.CompletedProcess[str]:
        entry_point = [sys.executable, str(self.entry_point)] if through_python else ["bash", str(self.script)]
        return subprocess.run(
            [*entry_point, *arguments], env=self.env, capture_output=True,
            encoding="utf-8", timeout=10,
        )

    def test_fallback_proxy_and_cleanup_keep_native_output_and_exit_status(self):
        self.env["EXPECT_BOT"] = "1"
        result = self._launch("--with-bot", "--debug")

        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertRegex(result.stderr, r"\+0800 DEBUG launcher launcher\.port_fallback preferred_port=2001 ")
        self.assertIn("native Django bind=0.0.0.0:2002", result.stdout)
        self.assertIn("native Vite proxy=http://127.0.0.1:2002", result.stdout)
        self.assertIn("--port 2000", result.stdout)
        self.assertIn("native Telegram network=1 -u manage.py run_bot --local-launcher --verbosity 2", result.stdout)
        self.assertIn("INFO launcher launcher.backend_starting port=2002 url=http://0.0.0.0:2002/", result.stdout)
        self.assertIn("ERROR launcher launcher.child_failed service=Vite exit_code=7", result.stderr)
        self.assertIn("INFO launcher launcher.stopping", result.stdout)
        self.assertEqual(Path(self.env["CLEANUP_TRACE"]).read_text(encoding="utf-8"), "django-stopped\n")

    def test_migration_failure_is_reported_and_no_services_start(self):
        self.env["MIGRATION_STATUS"] = "5"
        result = self._launch()

        self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
        self.assertIn("INFO launcher launcher.version version=9.8.7", result.stdout)
        self.assertIn("native Django migration", result.stdout)
        self.assertIn("ERROR launcher launcher.migration_failed exit_code=5", result.stderr)
        self.assertNotIn("backend_starting", result.stdout)
        self.assertNotIn("native TRON address cache warmup", result.stdout)
        self.assertNotIn("DEBUG", result.stderr)

    def test_with_bot_streams_polling_to_the_console_without_debug(self):
        self.env["EXPECT_BOT"] = "1"
        result = self._launch("--with-bot")

        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertIn("INFO launcher launcher.bot_starting", result.stdout)
        self.assertIn(
            "native Telegram network=1 -u manage.py run_bot --local-launcher --verbosity 1",
            result.stdout.splitlines(),
        )
        self.assertNotIn("DEBUG launcher", result.stdout + result.stderr)

    def test_python_run_starts_and_stops_its_supervisor_without_arguments(self):
        del self.env["BACKEND_HOST"]
        self.env["EXPECT_BOT"] = "1"
        result = self._launch(through_python=True)

        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertIn("launcher.migration_finished", result.stdout)
        self.assertLess(result.stdout.index("launcher.migration_finished"), result.stdout.index("launcher.bot_starting"))
        self.assertIn("native Django local_support=1", result.stdout)
        self.assertIn("native TRON address cache warmup", result.stdout)
        self.assertNotIn("native TRON scanner", result.stdout)
        self.assertIn(
            "native Telegram network=1 -u manage.py run_bot --local-launcher --verbosity 1",
            result.stdout.splitlines(),
        )
        self.assertTrue(Path(f"{self.env['CLEANUP_TRACE']}.bot-stopped").is_file())
        self.assertNotIn("DEBUG launcher", result.stdout + result.stderr)

    def test_python_run_prewarms_addresses_before_starting_and_cleans_up_the_scanner(self):
        self.env.update(ENABLE_TRON_NETWORK="1", EXPECT_SCANNER="1")
        result = self._launch("--debug", through_python=True)

        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertLess(
            result.stdout.index("launcher.migration_finished"), result.stdout.index("native TRON address cache warmup"),
        )
        self.assertLess(
            result.stdout.index("native TRON address cache warmup"), result.stdout.index("native TRON scanner"),
        )
        self.assertIn(
            "native TRON scanner -u manage.py scan_tron_blocks --local-launcher --verbosity 2",
            result.stdout.splitlines(),
        )
        self.assertTrue(Path(f"{self.env['CLEANUP_TRACE']}.scanner-stopped").is_file())
        self.assertNotIn("native Telegram", result.stdout)

    def test_cache_warmup_failure_and_scanner_exit_do_not_stop_web_services(self):
        self.env.update(
            ENABLE_TRON_NETWORK="1", EXPECT_SCANNER="1",
            WARMUP_STATUS="4", SCANNER_STATUS="5", VITE_EXIT_DELAY="1.2",
        )
        result = self._launch()

        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertIn("WARNING launcher launcher.tron_cache_warmup_failed exit_code=4", result.stderr)
        self.assertIn("WARNING launcher launcher.tron_scan_exited exit_code=5", result.stderr)
        self.assertIn("ERROR launcher launcher.child_failed service=Vite exit_code=7", result.stderr)

    def test_ipv6_loopback_hosts_start_supervision_and_preserve_proxy(self):
        self.env.update(BACKEND_HOST="::1", FRONTEND_HOST="[::1]", EXPECT_BOT="1")
        result = self._launch()

        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertIn("native Django bind=[::1]:2002", result.stdout)
        self.assertIn("native Django local_support=1", result.stdout)
        self.assertIn("native Telegram network=1 -u manage.py run_bot --local-launcher --verbosity 1", result.stdout)
        self.assertIn("native Vite proxy=http://[::1]:2002", result.stdout)
        self.assertIn("--host ::1 --port 2000", result.stdout)

    def test_either_non_loopback_web_binding_skips_default_supervision(self):
        for backend_host, frontend_host in (("0.0.0.0", "127.0.0.1"), ("127.0.0.1", "0.0.0.0")):
            with self.subTest(backend_host=backend_host, frontend_host=frontend_host):
                Path(f"{self.env['CLEANUP_TRACE']}.ready").unlink(missing_ok=True)
                self.env.update(BACKEND_HOST=backend_host, FRONTEND_HOST=frontend_host, BOT_LOCAL_SUPPORT_SETTINGS="1")
                result = self._launch()

                self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                self.assertIn("INFO launcher launcher.bot_disabled", result.stdout)
                self.assertIn("native Django local_support=0", result.stdout)
                self.assertNotIn("native Telegram", result.stdout)


class TronCommandLoggingTests(DjangoTestCase):
    def setUp(self):
        settings = BotSettings.load()
        settings.tron_monitor_enabled = True
        settings.tron_api_key = "synthetic-tron-key-for-command-tests"
        settings.save()

    def _set_scanner_output(self, enabled):
        response = self.client.patch(
            "/api/logs/settings/", {"tron_scan_log_enabled": enabled}, content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)

    @patch("botcore.management.commands.scan_tron_blocks.configure_tron_provider")
    @patch("botcore.management.commands.scan_tron_blocks.local_database_process_lock")
    def test_local_scanner_reports_disabled_without_opening_network_or_lock(self, lock, configure):
        self._set_scanner_output(False)
        for env in ({}, {"ENABLE_TRON_NETWORK": "0"}):
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                stdout = StringIO()
                call_command("scan_tron_blocks", "--local-launcher", stdout=stdout)

                lines = stdout.getvalue().splitlines()
                self.assertEqual(len(lines), 1)
                self.assertIn("INFO botcore.tron tron.scan_disabled", lines[0])
                self.assertIn("TRON 网络访问未开启", lines[0])
                self.assertIn("ENABLE_TRON_NETWORK=1", lines[0])
        lock.assert_not_called()
        configure.assert_not_called()

    @patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "1", "TRONGRID_API_KEY": ""})
    @patch("botcore.management.commands.scan_tron_blocks.refresh_monitored_addresses")
    @patch("botcore.management.commands.scan_tron_blocks.scan_blocks")
    def test_local_scanner_waits_for_credentials_then_recovers_from_failed_batch(self, scan, refresh):
        settings = BotSettings.load()
        settings.tron_api_key = ""
        settings.save(update_fields=["tron_api_key"])
        wait_intervals = []

        @contextmanager
        def lock(worker, stop_event, on_wait):
            self.assertEqual(worker, "tron-scanner")

            def wait(seconds):
                wait_intervals.append(seconds)
                if len(wait_intervals) == 1:
                    BotSettings.objects.update(tron_api_key="first-synthetic-key")
                elif len(wait_intervals) == 2:
                    BotSettings.objects.update(tron_api_key="second-synthetic-key")
                else:
                    stop_event.set()

            with patch.object(stop_event, "wait", side_effect=wait):
                yield True

        scan.side_effect = [HTTPError("https://example.test/secret", 429, "private", None, None), {"scanned": 1}]
        stdout, stderr = StringIO(), StringIO()
        with patch("botcore.management.commands.scan_tron_blocks.local_database_process_lock", new=lock):
            call_command("scan_tron_blocks", "--local-launcher", stdout=stdout, stderr=stderr)

        self.assertEqual(wait_intervals, [15, 15, 30])
        self.assertEqual([item.args[0].api_keys for item in scan.call_args_list], [
            ["first-synthetic-key"], ["second-synthetic-key"],
        ])
        self.assertEqual(refresh.call_args_list, [call(), call()])
        self.assertIn("tron.scan_configuration_waiting", stderr.getvalue())
        self.assertIn("tron.scan_retry_scheduled", stderr.getvalue())
        self.assertIn("http_status=429", stderr.getvalue())
        self.assertNotIn("https://example.test/secret", stderr.getvalue())
        self.assertIn("tron.scan_finished", stdout.getvalue())
        self.assertIn("tron.scan_stopped", stdout.getvalue())

    @patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "1"})
    @patch("botcore.management.commands.monitor_tron.poll_enabled_addresses")
    def test_monitor_reports_start_business_activity_and_stop(self, poll):
        poll.return_value = {"checked": 2, "updated": 2, "errors": 0}
        stdout, stderr = StringIO(), StringIO()

        call_command("monitor_tron", "--once", stdout=stdout, stderr=stderr)

        started, finished, stopped = stdout.getvalue().splitlines()
        self.assertIn("INFO botcore.tron tron.monitor_started", started)
        self.assertRegex(finished, r"INFO botcore\.tron tron\.monitor_finished .*checked=2 updated=2 errors=0")
        self.assertRegex(finished, r"duration_ms=\d+")
        self.assertIn("INFO botcore.tron tron.monitor_stopped", stopped)
        self.assertEqual(stderr.getvalue(), "")

    @patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "1"})
    @patch("botcore.management.commands.scan_tron_blocks.scan_blocks")
    def test_scanner_failure_surfaces_only_status_and_type(self, scan):
        self._set_scanner_output(False)
        scan.side_effect = HTTPError("https://example.test/synthetic-tron-key", 429, "private detail", None, None)
        stdout, stderr = StringIO(), StringIO()

        with self.assertRaises(CommandError) as raised:
            call_command("scan_tron_blocks", "--once", stdout=stdout, stderr=stderr)

        failure = str(raised.exception)
        self.assertIn("ERROR botcore.tron tron.scan_failed", failure)
        self.assertIn("error_type=HTTPError http_status=429", failure)
        self.assertEqual(stdout.getvalue(), "")
        logs = stdout.getvalue() + stderr.getvalue() + "".join(traceback.format_exception(raised.exception))
        for private_value in ("synthetic-tron-key", "private detail", "https://example.test"):
            self.assertNotIn(private_value, logs)

    @patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "1"})
    @patch("botcore.management.commands.scan_tron_blocks.scan_blocks", return_value={"scanned": 2})
    def test_scanner_runs_silently_when_output_is_disabled(self, scan):
        self._set_scanner_output(False)
        stdout = StringIO()

        call_command("scan_tron_blocks", "--once", "--verbosity", "2", stdout=stdout)

        scan.assert_called_once()
        self.assertEqual(stdout.getvalue(), "")

    @patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "1"})
    @patch("botcore.management.commands.scan_tron_blocks.time.sleep", side_effect=[None, None, KeyboardInterrupt])
    @patch("botcore.management.commands.scan_tron_blocks.scan_blocks")
    def test_running_scanner_observes_changes_without_restart(self, scan, sleep):
        def batch(*args, **kwargs):
            number = scan.call_count
            if number == 2:
                self._set_scanner_output(False)
            if number == 3:
                self._set_scanner_output(True)
            return {"scanned": number}

        scan.side_effect = batch
        stdout = StringIO()
        with self.assertRaises(KeyboardInterrupt):
            call_command("scan_tron_blocks", stdout=stdout)

        started, first, third, stopped = stdout.getvalue().splitlines()
        self.assertIn("tron.scan_started", started)
        self.assertIn("scanned=1", first)
        self.assertIn("scanned=3", third)
        self.assertIn("tron.scan_stopped", stopped)
        self.assertEqual(sleep.call_count, 3)

    @patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "1"})
    @patch("botcore.management.commands.scan_tron_blocks.get_tron_scan_log_enabled", side_effect=OperationalError)
    @patch("botcore.management.commands.scan_tron_blocks.scan_blocks", return_value={"scanned": 1})
    def test_scanner_restores_normal_output_when_switch_cannot_be_read(self, scan, read_setting):
        stdout = StringIO()

        call_command("scan_tron_blocks", "--once", stdout=stdout)

        scan.assert_called_once()
        self.assertEqual(read_setting.call_count, 3)
        self.assertIn("tron.scan_finished", stdout.getvalue())
