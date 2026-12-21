"""不同 WSGI 请求和迁移子进程均独立打开同一把锁。"""

import fcntl
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import sleep
from unittest.mock import Mock, patch

from bot_deploy import online_migrations
from bot_deploy.schema_lock import guard_requests, open_schema_lock


class SchemaLockTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.lock = self.enterContext(open_schema_lock(self.root))

    def exclusive(self):
        fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_ddl_waits_for_every_response_including_stream_cleanup(self):
        response = Mock()
        response.__iter__ = Mock(return_value=iter([b"ok"]))
        response.close.side_effect = lambda: self.assertRaises(BlockingIOError, self.exclusive)
        application = guard_requests(Mock(return_value=response), self.root)
        first = application({}, Mock())
        second = application({}, Mock())
        self.assertRaises(BlockingIOError, self.exclusive)
        first.close()
        first.close()
        self.assertRaises(BlockingIOError, self.exclusive)
        self.assertEqual(list(second), [b"ok"])
        self.assertEqual(response.close.call_count, 2)
        self.exclusive()

    def test_queued_request_is_dispatched_once_after_schema_commit(self):
        started = Event()
        handler = Mock(return_value=[b"written"])
        application = guard_requests(handler, self.root)

        def send():
            started.set()
            return list(application({"REQUEST_METHOD": "POST"}, Mock()))

        with ThreadPoolExecutor(max_workers=1) as pool:
            self.exclusive()
            try:
                result = pool.submit(send)
                self.assertTrue(started.wait(2))
                self.assertRaises(TimeoutError, result.result, timeout=0.05)
                handler.assert_not_called()
            finally:
                fcntl.flock(self.lock, fcntl.LOCK_UN)
            self.assertEqual(result.result(timeout=2), [b"written"])
            handler.assert_called_once()

    def test_waiting_migration_drains_old_readers_before_admitting_new_ones(self):
        draining, attempted = Event(), Event()
        order = []
        application = guard_requests(lambda *_: [b"ok"], self.root)
        old = application({}, Mock())

        def reader():
            attempted.set()
            list(application({}, Mock()))
            order.append("next")

        def migration():
            with online_migrations._schema_lock(self.root):
                order.append("migration")

        def wait_for_reader(seconds):
            draining.set()
            sleep(seconds)

        with (
            ThreadPoolExecutor(max_workers=2) as pool,
            patch.object(online_migrations, "sleep", wait_for_reader),
            patch.object(online_migrations, "SCHEMA_WAIT_SECONDS", 3),
        ):
            try:
                writer = pool.submit(migration)
                self.assertTrue(draining.wait(1))
                new = pool.submit(reader)
                self.assertTrue(attempted.wait(1))
                self.assertRaises(TimeoutError, new.result, timeout=0.05)
            finally:
                old.close()
            writer.result(timeout=1)
            new.result(timeout=1)
        self.assertEqual(order, ["migration", "next"])

    def test_application_and_stream_failures_release_lock(self):
        def broken():
            yield b"start"
            raise ValueError

        for handler in (Mock(side_effect=ValueError), Mock(return_value=broken())):
            with self.assertRaises(ValueError):
                list(guard_requests(handler, self.root)({}, Mock()))
            self.exclusive()
            fcntl.flock(self.lock, fcntl.LOCK_UN)
            handler.assert_called_once()

    def test_disconnect_in_stream_closes_the_underlying_iterator_once(self):
        stream = Mock()
        stream.__iter__ = Mock(return_value=stream)
        stream.__next__ = Mock(return_value=b"first")
        response = guard_requests(Mock(return_value=stream), self.root)({}, Mock())
        iterator = iter(response)
        self.assertEqual(next(iterator), b"first")
        iterator.close()
        response.close()
        stream.close.assert_called_once()
        self.exclusive()

    def test_refuses_symlink(self):
        path = self.root / ".schema.lock"
        path.unlink()
        path.symlink_to(self.root / "outside")
        with self.assertRaises(OSError):
            open_schema_lock(self.root)
        self.assertFalse((self.root / "outside").exists())
