"""托管升级和维护恢复共用的快照必须在发布前清理临时预览。"""

import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from bot_deploy.supervisor import RuntimeFailure, snapshot


class SnapshotPrivacyTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.database = root / "live.sqlite3"
        self.backups = root / "backups"
        self.backups.mkdir()
        self.target = self.backups / "snapshot.sqlite3"
        self.active = self.enterContext(closing(sqlite3.connect(self.database)))
        self.active.execute("PRAGMA journal_mode=WAL")
        self.active.execute("""
            CREATE TABLE botcore_barkpersonalnotice (
                id INTEGER PRIMARY KEY, private_preview TEXT, next_attempt_at TEXT, lease_id TEXT, attempts INTEGER
            )
        """)
        self.active.executemany("INSERT INTO botcore_barkpersonalnotice VALUES(?,?,?,?,?)", [
            (1, "synthetic-retry-" * 1000, "later", None, 1),
            (2, "synthetic-lease", "soon", "lease", 2),
            (3, None, "manual-test", None, 0),
            (4, None, "time-only", None, 0),
        ])
        self.active.commit()

    def test_pending_and_leased_previews_do_not_survive_in_snapshot_or_free_pages(self):
        query = "SELECT * FROM botcore_barkpersonalnotice ORDER BY id"
        before = self.active.execute(query).fetchall()
        snapshot(self.database, self.target)
        self.assertEqual(self.active.execute(query).fetchall(), before)
        with closing(sqlite3.connect(self.target)) as backup:
            self.assertEqual(backup.execute(query).fetchall(), [
                (1, None, None, None, 1), (2, None, None, None, 2), *before[2:],
            ])
            self.assertEqual(backup.execute("PRAGMA quick_check").fetchone(), ("ok",))
        self.assertNotIn(b"synthetic-", self.target.read_bytes())
        self.assertEqual(list(self.backups.iterdir()), [self.target])

    def test_copy_that_cannot_be_sanitized_is_never_published(self):
        for action in ("IGNORE", "ABORT, 'blocked'"):
            with self.subTest(action=action):
                self.active.execute(f"""
                    CREATE TRIGGER block_preview BEFORE UPDATE ON botcore_barkpersonalnotice
                    BEGIN SELECT RAISE({action}); END
                """)
                self.active.commit()
                with self.assertRaises((RuntimeFailure, sqlite3.Error)):
                    snapshot(self.database, self.target)
                self.assertEqual(list(self.backups.iterdir()), [])
                self.active.execute("DROP TRIGGER block_preview")
                self.assertEqual(self.active.execute(
                    "SELECT COUNT(*) FROM botcore_barkpersonalnotice WHERE private_preview IS NOT NULL"
                ).fetchone(), (2,))
