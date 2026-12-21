"""在回环端口用真实 Gunicorn 验证候选隔离、共享监听和慢请求排空。"""

import errno
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import Mock, patch

from bot_deploy import handoff, runtime
from bot_deploy.state import State, StateError


APP = """
import json
import os
import signal
import time
from pathlib import Path

version = Path.cwd().name
root = Path(os.environ["BOT_DEPLOY_ROOT"])

def application(environ, start_response):
    status = "200 OK"
    body = version.encode()
    if environ["PATH_INFO"] == "/deployment-health/":
        with Path("checks").open("a") as output:
            print(os.getpid(), file=output)
        if Path("pause-probe").exists():
            Path("waiting").touch()
            deadline = time.monotonic() + 15
            while Path("pause-probe").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            status = "503 Service Unavailable"
        if Path("unhealthy").exists():
            status = "503 Service Unavailable"
        body = json.dumps({"version": version, "status": "ok"}).encode()
    elif environ["PATH_INFO"] == "/slow":
        with (root / "writes").open("a") as output:
            print(version + environ.get("QUERY_STRING", ""), file=output)
        deadline = time.monotonic() + 10
        while not (root / "finish").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    elif environ["PATH_INFO"] == "/pid":
        body = str(os.getpid()).encode()
        if environ["REQUEST_METHOD"] == "POST":
            os.kill(os.getpid(), signal.SIGTERM)
    start_response(status, [("Content-Length", str(len(body)))])
    return [body]
"""


class HandoffSignalTests(unittest.TestCase):
    alive = True

    def test_exiting_master_is_reaped_before_retrying_group_signal(self):
        process = Mock(pid=42)
        with patch.object(os, "killpg", side_effect=[PermissionError, ProcessLookupError]) as send:
            runtime._signal_group(process, signal.SIGKILL)
        process.wait.assert_called_once_with(timeout=0.2)
        self.assertEqual(send.call_count, 2)

    def test_signal_permission_error_on_live_group_is_not_ignored(self):
        process = Mock(pid=42)
        process.wait.side_effect = subprocess.TimeoutExpired("gunicorn", 0.2)
        with patch.object(os, "killpg", side_effect=PermissionError), self.assertRaises(PermissionError):
            runtime._signal_group(process, signal.SIGKILL)

    @staticmethod
    def wsgi(environ, start_response):
        start_response("200 OK", [])
        return [json.dumps({"version": Path.cwd().name, "status": "ok"}).encode()]

    def test_disconnect_is_not_permission_to_serve(self):
        parent, worker_end = socket.socketpair()
        parent.close()
        with (
            patch.dict(os.environ, BOT_HANDOFF_FD=str(worker_end.detach())),
            self.assertRaisesRegex(RuntimeError, "未收到"),
        ):
            handoff.post_worker_init(self)

    def test_one_marker_is_visible_to_both_workers_and_replacements(self):
        parent, worker_end = socket.socketpair()
        with parent, worker_end, patch.object(State, "current_version", return_value=Path.cwd().name):
            parent.sendall(b"G")
            parent.shutdown(socket.SHUT_WR)
            for _ in range(runtime.WEB_WORKERS + 1):
                with patch.dict(os.environ, BOT_HANDOFF_FD=str(os.dup(worker_end.fileno())), BOT_DEPLOY_ROOT="."):
                    handoff.post_worker_init(self)


@unittest.skipUnless(find_spec("gunicorn"), "交接测试需要托管镜像使用的 Gunicorn。")
class WebHandoffTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.state = State(self.root)
        self.state.initialize()
        self.old = self.state.releases / "2.6.7"
        self.new = self.state.releases / "2.6.8"
        for release in (self.old, self.new):
            executable = release / ".venv/bin/python"
            executable.parent.mkdir(parents=True)
            executable.symlink_to(sys.executable)
        self.state.activate(self.old.name)

        # 子进程复用真实的就绪钩子，测试应用不加载站点配置、数据库或外部网络。
        package = self.root / "bot_deploy"
        package.mkdir()
        for name in ("__init__.py", "state.py", "handoff.py"):
            shutil.copyfile(Path(runtime.__file__).with_name(name), package / name)
        (package / "web.py").write_text(APP)
        with patch.dict(os.environ, {
            "PYTHONPATH": os.pathsep.join([str(self.root), str(Path(find_spec("gunicorn").origin).parent.parent)]),
            "GUNICORN_CMD_ARGS": f'--capture-output --error-logfile "{self.root}/gunicorn.log"',
        }, clear=True):
            self.server = runtime.Runtime(self.state.database)
        self.addCleanup(self.server.stop)
        for port in range(2020, 2001, -1):
            self.address = ("127.0.0.1", port)
            url = f"http://127.0.0.1:{port}/deployment-health/"
            try:
                with patch.object(runtime, "WEB_ADDRESS", self.address), patch.object(runtime, "HEALTH_URL", url):
                    self.server.start_web(self.old)
            except OSError as error:
                if error.errno != errno.EADDRINUSE:
                    raise
            else:
                self.enterContext(patch.object(runtime, "WEB_ADDRESS", self.address))
                self.enterContext(patch.object(runtime, "HEALTH_URL", url))
                return
        self.skipTest("本机 2002–2020 端口均被占用。")

    def request(self, path="/", method="GET"):
        connection = HTTPConnection(*self.address, timeout=12 if method == "POST" else 2)
        try:
            connection.request(method, path)
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            return response.read().decode()
        finally:
            connection.close()

    def test_serves_new_requests_while_draining_one_in_flight_write(self):
        with ThreadPoolExecutor(max_workers=2) as workers:
            preparing = workers.submit(self.server.prepare_web, self.new, self.old.name)
            while not preparing.done():
                self.assertEqual(self.request(), self.old.name)
                sleep(0.01)
            preparing.result()
            probes = (self.new / "checks").read_text().splitlines()
            self.assertEqual(len(set(probes)), runtime.WEB_WORKERS)
            for _ in range(8):
                self.assertEqual(self.request(), self.old.name)

            # 占住一名旧进程。新版须在旧 POST 返回之前开始服务。
            slow = workers.submit(self.request, "/slow", "POST")
            try:
                deadline = monotonic() + 5
                while not (self.root / "writes").exists():
                    self.assertLess(monotonic(), deadline)
                    sleep(0.01)
                self.state.activate(self.new.name)
                promoting = workers.submit(self.server.promote_web, self.new)
                deadline = monotonic() + 5
                while (served := self.request()) != self.new.name:
                    self.assertEqual(served, self.old.name)
                    self.assertLess(monotonic(), deadline)
                    sleep(0.01)
                self.assertFalse(slow.done())
                self.assertEqual(json.loads(self.request("/deployment-health/"))["version"], self.new.name)
            finally:
                (self.root / "finish").touch()
            self.assertEqual(slow.result(timeout=5), self.old.name)
            promoting.result(timeout=5)
        self.assertEqual((self.root / "writes").read_text().splitlines(), [self.old.name])
        self.assertEqual(self.request(), self.new.name)

    def test_worker_restarted_after_handoff_accepts_connections(self):
        self.server.prepare_web(self.new, self.old.name)
        initial_pids = set((self.new / "checks").read_text().splitlines())
        self.state.activate(self.new.name)
        self.server.promote_web(self.new)
        self.assertIn(self.request("/pid", "POST"), initial_pids)
        # 控制端已关闭；替补进程无需再向托管进程申请交接。
        deadline = monotonic() + 10
        while self.request("/pid") in initial_pids:
            self.assertLess(monotonic(), deadline)
            sleep(0.02)
        self.assertEqual(runtime.health(), self.new.name)

    def test_ready_worker_exit_before_promotion_preserves_old_site(self):
        old_web = self.server.web
        self.server.prepare_web(self.new, self.old.name)
        ready_pids = (self.new / "checks").read_text().splitlines()
        self.assertEqual(len(set(ready_pids)), runtime.WEB_WORKERS)
        # 令替补进程停在预检内部，已退出进程的就绪记录不能继续用于切流。
        (self.new / "pause-probe").touch()
        pid = int(ready_pids[0])
        self.assertGreater(pid, 1)
        self.assertEqual(os.getpgid(pid), self.server._pending.master.pid)
        os.kill(pid, signal.SIGKILL)
        try:
            deadline = monotonic() + 10
            while not (self.new / "waiting").exists():
                self.assertLess(monotonic(), deadline)
                self.assertEqual(self.request(), self.old.name)
                sleep(0.02)
            self.state.activate(self.new.name)
            with self.assertRaises(runtime.RuntimeFailure):
                self.server.promote_web(self.new)
            self.assertIs(self.server.web, old_web)
            self.assertEqual(self.request(), self.old.name)
        finally:
            self.server.discard_web()
            self.state.activate(self.old.name)
            self.server.recover_web(self.old, self.new.name)
        self.assertIs(self.server.web, old_web)
        self.assertEqual(runtime.health(), self.old.name)

    def test_pointer_failure_leaves_busy_old_workers_and_their_writes_alone(self):
        old_web = self.server.web
        self.server.prepare_web(self.new, self.old.name)
        writes = self.root / "writes"
        with ThreadPoolExecutor(max_workers=runtime.WEB_WORKERS) as workers:
            ids = range(runtime.WEB_WORKERS)
            pending = [workers.submit(self.request, f"/slow?{i}", "POST") for i in ids]
            try:
                deadline = monotonic() + 5
                while not writes.exists() or len(writes.read_text().splitlines()) < len(pending):
                    self.assertLess(monotonic(), deadline)
                    sleep(0.01)
                with patch.object(Path, "replace", side_effect=OSError("rename failed")), self.assertRaises(StateError):
                    self.state.activate(self.new.name)
                self.assertEqual(self.state.current_version(), self.old.name)
                self.server.discard_web()
                # 旧进程都在处理写入。此时探测超时无法证明旧站已经退出。
                with patch.object(runtime, "health", side_effect=AssertionError("不应探测繁忙的原站")):
                    self.server.recover_web(self.old, self.new.name)
                self.assertIs(self.server.web, old_web)
                self.assertIsNone(old_web.poll())
                self.assertTrue(all(not request.done() for request in pending))
            finally:
                (self.root / "finish").touch()
            for request in pending:
                self.assertEqual(request.result(timeout=5), self.old.name)
        self.assertCountEqual(writes.read_text().splitlines(), [f"{self.old.name}{i}" for i in ids])
        self.assertEqual(self.request(), self.old.name)

    def test_failed_probe_keeps_old_web_accepting_connections(self):
        (self.new / "unhealthy").touch()
        old_web = self.server.web
        with self.assertRaises(runtime.RuntimeFailure):
            self.server.prepare_web(self.new, self.old.name)
        self.assertIs(self.server.web, old_web)
        self.assertEqual(self.request(), self.old.name)
        self.assertEqual(runtime.health(), self.old.name)
        (self.new / "unhealthy").unlink()
        self.server.prepare_web(self.new, self.old.name)
        self.state.activate(self.new.name)
        self.server.promote_web(self.new)
        self.assertEqual(self.request(), self.new.name)
