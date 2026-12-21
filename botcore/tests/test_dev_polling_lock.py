import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase


PROCESS_TIMEOUT_SECONDS = 30

FAKE_SUPERVISOR = """
import sys
import time
from pathlib import Path
from unittest.mock import patch

import django

django.setup()

from django.core.management import call_command

from botcore import local_process_lock

local_process_lock._LOCK_DIRECTORY = Path(sys.argv[1])

def fake_supervise(self, bot_ids, timeout, stop_event, *, local_launcher):
    print("test.supervising", flush=True)
    # 由测试进程发退出信号，避免持有者在其他子进程启动时提前释放锁。
    stop_event.wait()
    if sys.argv[2] == "hold":
        print("test.shutting_down", flush=True)
        release = Path(sys.argv[1]) / "release-holder"
        deadline = time.monotonic() + 30
        while not release.exists() and time.monotonic() < deadline:
            time.sleep(0.02)

# 这里只验证空库的启动器进程锁，不需要实际开关表。
with patch("botcore.bot.polling.BotPolling.supervise", new=fake_supervise), patch(
    "botcore.management.commands.run_bot.network_enabled", return_value=True,
):
    call_command("run_bot", *sys.argv[3:])
"""


class LauncherPollingLockTests(TestCase):
    lock_warning = "警告 [Telegram] 同一个数据库已有本地轮询进程，正在等待接管。"

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.database = self.directory / "test.sqlite3"
        self.database.touch()
        self.alias = self.directory / "same.sqlite3"
        self.alias.symlink_to(self.database)

    def _launch(self, name: str, database: Path, *options: str, hold_shutdown: bool = False):
        env = {
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "config.settings",
            "DATABASE_URL": "",
            "SQLITE_NAME": str(database),
            "ENABLE_TELEGRAM_NETWORK": "1",
            "ENABLE_TELEGRAM_ACCOUNT_NETWORK": "0",
            "ENABLE_TRON_NETWORK": "0",
            "PYTHON_DOTENV_DISABLED": "1",
            "TELEGRAM_POLL_TIMEOUT": "1",
            "REDIS_URL": "",
        }
        output = self.directory / f"{name}.log"
        with output.open("w", encoding="utf-8") as log:
            process = subprocess.Popen(
                [sys.executable, "-u", "-c", FAKE_SUPERVISOR, str(self.directory),
                 "hold" if hold_shutdown else "release", *options],
                cwd=Path(__file__).resolve().parents[2],
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        self.addCleanup(self._stop, process)
        return process, output

    @staticmethod
    def _stop(process: subprocess.Popen) -> None:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=PROCESS_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=PROCESS_TIMEOUT_SECONDS)

    def _wait_for(self, process: subprocess.Popen, output: Path, marker: str) -> str:
        deadline = time.monotonic() + PROCESS_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            logs = output.read_text(encoding="utf-8")
            if marker in logs:
                return logs
            if process.poll() is not None:
                break
            time.sleep(0.02)
        self.fail(f"Missing {marker!r} in {output.read_text(encoding='utf-8')}")

    def test_launchers_serialize_on_absolute_database_path_and_take_over(self):
        holder, holder_output = self._launch("holder", self.database, "--local-launcher", hold_shutdown=True)
        self._wait_for(holder, holder_output, "test.supervising")

        waiting, waiting_output = self._launch("waiting", self.alias, "--local-launcher")
        logs = self._wait_for(waiting, waiting_output, self.lock_warning)
        self.assertNotIn("test.supervising", logs)

        other, other_output = self._launch("other", self.directory / "other.sqlite3", "--local-launcher")
        self._wait_for(other, other_output, "test.supervising")
        self._stop(other)

        cancelled, cancelled_output = self._launch("cancelled", self.database, "--local-launcher")
        self._wait_for(cancelled, cancelled_output, self.lock_warning)
        self._stop(cancelled)
        self.assertEqual(cancelled.returncode, 0, cancelled_output.read_text(encoding="utf-8"))
        self.assertNotIn("test.supervising", cancelled_output.read_text(encoding="utf-8"))

        holder.send_signal(signal.SIGINT)
        self._wait_for(holder, holder_output, "test.shutting_down")
        time.sleep(1.1)  # Give the waiting launcher at least one attempt during teardown.
        self.assertNotIn("test.supervising", waiting_output.read_text(encoding="utf-8"))
        (self.directory / "release-holder").touch()
        self.assertEqual(holder.wait(timeout=PROCESS_TIMEOUT_SECONDS), 0, holder_output.read_text(encoding="utf-8"))
        logs = self._wait_for(waiting, waiting_output, "test.supervising")
        self.assertEqual(logs.count(self.lock_warning), 1)

    def test_direct_command_is_outside_the_launcher_lock(self):
        holder, holder_output = self._launch("holder", self.database, "--local-launcher")
        self._wait_for(holder, holder_output, "test.supervising")

        direct, direct_output = self._launch("direct", self.database)
        logs = self._wait_for(direct, direct_output, "test.supervising")
        self.assertNotIn(self.lock_warning, logs)
