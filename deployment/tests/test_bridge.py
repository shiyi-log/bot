"""验证临时站只标识真实健康响应，并与版本任务互斥。"""

import os
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from bot_deploy.bridge import Bridge, create_application
from bot_deploy.state import State, StateError


class BridgeTests(TestCase):
    def setUp(self):
        self.state = State(Path(self.enterContext(TemporaryDirectory())))
        self.state.initialize()
        (self.state.releases / "2.6.8").mkdir()
        self.state.activate("2.6.8")

    def test_image_reservation_blocks_only_new_jobs_and_other_bridges(self):
        other = State(self.state.root)
        with self.state.reserve_handoff("2.6.8"):
            self.assertEqual(other.current_version(), "2.6.8")
            self.assertIsNone(other.job())
            with self.assertRaises(StateError):
                other.enqueue("upgrade", "2.6.8", "2.6.9")
            with self.assertRaises(StateError), other.reserve_handoff("2.6.8"):
                self.fail("不应启动第二个临时站")
        other.enqueue("upgrade", "2.6.8", "2.6.9")
        with self.assertRaises(StateError), self.state.reserve_handoff("2.6.8"):
            self.fail("已有版本任务")

    def test_journal_wrong_version_or_bad_marker_blocks_launch(self):
        with self.assertRaises(StateError), self.state.reserve_handoff("2.6.7"):
            self.fail("版本不符")
        self.state.write_journal({"job_id": "pending"})
        with self.assertRaises(StateError), self.state.reserve_handoff("2.6.8"):
            self.fail("正在恢复")
        with patch.dict(os.environ, BOT_BRIDGE_NAME="bad\nvalue"), self.assertRaises(StateError):
            create_application()

    def test_marker_only_on_get_health_preserves_status_and_body(self):
        def application(environ, start_response):
            start_response("503 Service Unavailable", [("Cache-Control", "no-store")])
            return [b"unavailable"]

        bridge = Bridge(application, "web-test", ExitStack())
        for path, method in [("/", "GET"), ("/api/", "GET"), ("/deployment-health/", "POST"),
                             ("/deployment-health/", "GET")]:
            response = Mock()
            self.assertEqual(bridge({"REQUEST_METHOD": method, "PATH_INFO": path}, response), [b"unavailable"])
            status, headers, *_ = response.call_args.args
            self.assertEqual(status, "503 Service Unavailable")
            self.assertEqual(dict(headers)["Cache-Control"], "no-store")
            marked = path == "/deployment-health/" and method == "GET"
            self.assertEqual(dict(headers).get("X-Bot-Handoff"), "web-test" if marked else None)
