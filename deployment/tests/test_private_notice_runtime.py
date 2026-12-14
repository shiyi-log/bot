"""使用假进程验证托管部署的独立私聊通知开关和重启。"""

import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

from bot_deploy.runtime import WORKER_RETRY_SECONDS, Runtime


class PrivateNoticeRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.release = Path(self.enterContext(TemporaryDirectory()))
        self.command = self.release / "botcore/management/commands/deliver_private_notices.py"
        self.command.parent.mkdir(parents=True)
        self.enterContext(patch.dict("os.environ", {}, clear=True))
        self.enterContext(redirect_stdout(StringIO()))
        self.spawn = self.enterContext(patch.object(Runtime, "spawn"))
        self.runtime = Runtime(self.release / "data/db.sqlite3")

    def test_requires_explicit_network_and_command_in_current_release(self):
        self.runtime.env["ENABLE_PRIVATE_NOTICE_NETWORK"] = "1"
        self.runtime.start_workers(self.release)
        self.spawn.assert_not_called()

        self.command.touch()
        self.runtime.env.pop("ENABLE_PRIVATE_NOTICE_NETWORK")
        self.runtime.start_workers(self.release)
        self.spawn.assert_not_called()
        self.runtime.env.update(ENABLE_TELEGRAM_NETWORK="1", ENABLE_PRIVATE_NOTICE_NETWORK="0")
        self.runtime.start_workers(self.release)
        self.spawn.assert_called_once_with(self.release, "manage.py", "run_bot")

    def test_private_worker_restarts_independently_after_delay(self):
        self.command.touch()
        self.runtime.env["ENABLE_PRIVATE_NOTICE_NETWORK"] = "1"
        worker = Mock()
        worker.poll.return_value = 2
        self.spawn.return_value = worker
        start = call(self.release, "manage.py", "deliver_private_notices")
        with patch("bot_deploy.runtime.monotonic", return_value=0) as clock:
            self.runtime.start_workers(self.release)
            self.runtime.maintain_workers()
            self.assertEqual(self.spawn.call_args_list, [start])
            clock.return_value = WORKER_RETRY_SECONDS
            self.runtime.maintain_workers()
            self.assertEqual(self.spawn.call_args_list, [start, start])
