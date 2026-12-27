"""Django 并行工作进程也必须在解析外部地址前拒绝访问。"""

import multiprocessing
import socket
from unittest.mock import patch

from django.test import SimpleTestCase

from botcore.tests.runner import OfflineRunner


def _lookup_probe():
    # 即使隔离失效，探针也不会调用操作系统的解析器。
    with patch("_socket.getaddrinfo", return_value=[]) as resolver:
        try:
            socket.getaddrinfo("test.invalid", 443)
        except AssertionError:
            pass
        external = resolver.call_count
        socket.getaddrinfo("127.0.0.1", 2001)
        socket.getaddrinfo("::1", 2001)
        return external, resolver.call_count - external


def _spawn_probe(counter, out):
    with out, patch("django.setup"), patch("django.test.runner.setup_test_environment"):
        # 与 Django 5.2 的进程池使用同一个初始化入口，不创建测试数据库。
        OfflineRunner.parallel_test_suite.init_worker(counter, {}, {}, None, None, False, set())
        out.send(_lookup_probe())


class OfflineRunnerTests(SimpleTestCase):
    def test_local_resolution_only_in_current_process(self):
        self.assertEqual(_lookup_probe(), (0, 2))

    def test_spawned_worker_refuses_external_lookup_before_the_resolver(self):
        if multiprocessing.current_process().daemon:
            # 已在 Django 工作进程中，守护进程不能再派生子进程。
            self.assertEqual(_lookup_probe(), (0, 2))
            return
        ctx = multiprocessing.get_context("spawn")
        parent, child = ctx.Pipe(duplex=False)
        counter = ctx.Value("i", 0)
        worker = ctx.Process(target=_spawn_probe, args=(counter, child))
        with parent, child:
            worker.start()
            try:
                worker.join(timeout=20)
                self.assertEqual(worker.exitcode, 0)
                self.assertTrue(parent.poll())
                self.assertEqual(parent.recv(), (0, 2))
            finally:
                if worker.is_alive():
                    worker.terminate()
                    worker.join()
                worker.close()
