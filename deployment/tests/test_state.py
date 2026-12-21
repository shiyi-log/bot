import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from bot_deploy.state import State, StateError


class StateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "deployment"
        self.state = State(self.root)
        self.state.initialize()
        for version in ("0.8.0", "0.8.1", "0.8.2"):
            (self.state.releases / version).mkdir()

    def test_activate_persists_a_relative_pointer(self):
        self.assertIsNone(self.state.current_version())
        self.state.activate("0.8.1")
        reopened = State(self.root)
        self.assertEqual(reopened.current.readlink(), Path("releases/0.8.1"))
        self.assertEqual(reopened.current_version(), "0.8.1")
        reopened.activate("0.8.0")
        self.assertEqual(self.state.current_version(), "0.8.0")

    def finish_switch(self, action, target):
        job = self.state.enqueue(action, self.state.current_version(), target)
        self.state.mark(job, "preparing")
        self.state.mark(job, "switching")
        self.state.activate(target)
        self.state.mark(job, "succeeded")

    def test_only_completed_switches_replace_previous_release_in_both_directions(self):
        self.state.activate("0.8.0")
        self.assertEqual(self.state.previous_version(), "")
        self.finish_switch("upgrade", "0.8.1")
        saved = self.root / "previous.json"
        self.assertEqual(json.loads(saved.read_bytes()), {"current": "0.8.1", "previous": "0.8.0"})
        job = self.state.enqueue("upgrade", "0.8.1", "0.8.2")
        self.assertEqual(State(self.root).previous_version(), "0.8.0")
        self.state.mark(job, "failed")
        self.assertEqual(State(self.root).previous_version(), "0.8.0")
        self.finish_switch("rollback", "0.8.0")
        self.assertEqual(json.loads(saved.read_bytes()), {"current": "0.8.0", "previous": "0.8.1"})
        self.assertEqual(State(self.root).previous_version(), "0.8.1")

    def test_legacy_success_is_preserved_before_another_request_replaces_the_job(self):
        self.state.activate("0.8.0")
        self.finish_switch("upgrade", "0.8.1")
        (self.root / "previous.json").unlink(missing_ok=True)
        self.assertEqual(State(self.root).previous_version(), "0.8.0")
        job = self.state.enqueue("upgrade", "0.8.1", "0.8.2")
        self.state.mark(job, "failed")
        self.assertEqual(State(self.root).previous_version(), "0.8.0")

    def test_unwritable_previous_record_keeps_success_and_retries_before_next_request(self):
        self.state.activate("0.8.0")
        path = self.root / "previous.json"
        path.mkdir()
        with self.assertLogs("bot_deploy.state", level="WARNING") as logs:
            self.finish_switch("upgrade", "0.8.1")
        self.assertIn("bot.previous_release_unavailable", logs.output[0])
        self.assertEqual(self.state.job().status, "succeeded")
        self.assertEqual(State(self.root).previous_version(), "0.8.0")
        path.rmdir()
        next_job = self.state.enqueue("upgrade", "0.8.1", "0.8.2")
        self.assertEqual(next_job.status, "queued")
        self.assertEqual(State(self.root).previous_version(), "0.8.0")

    def test_invalid_previous_release_never_supplies_an_unrelated_asset_directory(self):
        self.state.activate("0.8.1")
        path = self.root / "previous.json"
        for content in (
            "invalid", "null", "{}",
            '{"current":"0.8.2","previous":"0.8.0"}',
            '{"current":"0.8.1","previous":"0.8.1"}',
            '{"current":"0.8.1","previous":"../0.8.0"}',
            '{"current":"0.8.1","previous":123}',
        ):
            with self.subTest(content=content):
                path.write_text(content)
                self.assertEqual(State(self.root).previous_version(), "")
        path.rename(self.root / "other")
        (self.root / "other").write_text('{"current":"0.8.1","previous":"0.8.0"}')
        path.symlink_to(self.root / "other")
        self.assertEqual(State(self.root).previous_version(), "")

    def test_pointer_rejects_other_locations_and_symlinked_directories(self):
        self.state.current.symlink_to(self.state.releases / "0.8.1")
        with self.assertRaises(StateError):
            self.state.current_version()
        with self.assertRaises(StateError):
            self.state.activate("0.8.2")
        self.state.current.unlink()
        (self.state.releases / "0.8.3").symlink_to("0.8.1", target_is_directory=True)
        with self.assertRaises(StateError):
            self.state.activate("0.8.3")

    def test_job_checks_direction_and_source_version(self):
        self.state.activate("0.8.1")
        for action, source, target in (
            ("upgrade", "0.8.0", "0.8.2"),
            ("upgrade", "0.8.1", "0.8.0"),
            ("rollback", "0.8.1", "0.8.2"),
            ("rollback", "0.8.1", "0.8.1"),
            ("upgrade", "0.8.1", "../0.8.2"),
        ):
            with self.subTest(action=action, source=source, target=target), self.assertRaises(StateError):
                self.state.enqueue(action, source, target)
        self.assertIsNone(self.state.job())

    def test_concurrent_requests_accept_one_job(self):
        self.state.activate("0.8.1")
        ready = Barrier(2)

        def enqueue(action, version):
            ready.wait(timeout=5)
            return State(self.root).enqueue(action, "0.8.1", version)

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = (
                executor.submit(enqueue, "rollback", "0.8.0"),
                executor.submit(enqueue, "upgrade", "0.8.2"),
            )
            results = [future.exception(timeout=5) for future in futures]
        self.assertEqual(results.count(None), 1)
        self.assertEqual(sum(isinstance(error, StateError) for error in results), 1)
        accepted = next(future.result() for future in futures if future.exception() is None)
        self.assertEqual(self.state.job(), accepted)

    def test_retains_recovery_journal_until_cleared(self):
        self.state.activate("0.8.1")
        job = self.state.enqueue("upgrade", "0.8.1", "0.8.2")
        self.state.mark(job, "preparing")
        self.state.mark(job, "switching")
        self.state.write_journal({"job": job.id, "backup": "before-update.sqlite3"})
        reopened = State(self.root)
        self.assertEqual(reopened.journal(), {"job": job.id, "backup": "before-update.sqlite3"})
        with self.assertRaises(StateError):
            reopened.mark(job, "succeeded")
        reopened.activate("0.8.2")
        reopened.mark(job, "succeeded", "已完成")
        self.assertEqual(self.state.job().message, "已完成")
        with self.assertRaises(StateError):
            self.state.enqueue("rollback", "0.8.2", "0.8.1")
        self.state.clear_journal()
        self.assertIsNone(reopened.journal())
        rollback = reopened.enqueue("rollback", "0.8.2", "0.8.1")
        with self.assertRaises(StateError):
            self.state.mark(job, "failed")
        self.assertEqual(self.state.job(), rollback)

    def test_failed_rename_leaves_pointer_and_job_unchanged(self):
        self.state.activate("0.8.1")
        job = self.state.enqueue("upgrade", "0.8.1", "0.8.2")
        with patch.object(Path, "replace", side_effect=OSError("simulated rename failure")):
            with self.assertRaises(StateError):
                self.state.activate("0.8.2")
            with self.assertRaises(StateError):
                self.state.mark(job, "preparing")
        self.assertEqual(self.state.current_version(), "0.8.1")
        self.assertEqual(self.state.job(), job)
        self.assertEqual(list(self.root.glob(".current-*")), [])
        self.assertEqual(list(self.root.glob(".job-*")), [])

    def test_rejects_corrupted_state_instead_of_overwriting_it(self):
        self.state.activate("0.8.1")
        job_path = self.root / "job.json"
        job_path.write_text("null", encoding="utf-8")
        with self.assertRaises(StateError):
            self.state.enqueue("rollback", "0.8.1", "0.8.0")
        self.assertEqual(job_path.read_text(encoding="utf-8"), "null")
