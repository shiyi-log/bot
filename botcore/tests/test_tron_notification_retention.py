import json
from datetime import datetime, timedelta, timezone
from io import StringIO
from unittest.mock import MagicMock, call, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase
from redis.exceptions import ConnectionError, WatchError

from botcore.tron.notification_events import queue_notifications
from botcore.tron.notification_retention import prune_tron_notifications
from botcore.tron.redis_store import TronRedisStore


class TronNotificationRetentionTests(SimpleTestCase):
    def setUp(self):
        self.client = MagicMock()
        self.pipeline = self.client.pipeline.return_value.__enter__.return_value
        self.pipeline.type.return_value = "none"
        self.store = TronRedisStore(self.client, "retention", require_initialized=True)
        self.notifications = "retention:tron:v1:records:notifications"
        self.bark = "retention:tron:v1:records:bark_notifications"
        self.bot_retries = "retention:tron:v1:records:notification_bot_retry"
        self.notification_index = "retention:tron:v1:records:notification_index"
        self.due = "retention:tron:v1:notifications:due"
        self.now = datetime(2026, 12, 12, tzinfo=timezone.utc)
        self.cutoff = self.now - timedelta(days=30)
        self.old = (self.cutoff - timedelta(seconds=1)).isoformat()
        self.records = {
            "retention:tron:v1:records:meta": {"initialized": {"version": 1}},
            self.notifications: {},
            self.bot_retries: {},
            self.bark: {},
            self.notification_index: {},
            "retention:tron:v1:records:events": {"43": {"id": 43}},
        }
        self.pipeline.hget.side_effect = self.read
        self.client.hscan_iter.side_effect = self.scan

    def read(self, key, field):
        record = self.records[key].get(field)
        return None if record is None else json.dumps(record)

    def scan(self, key, *, count):
        return iter((field, json.dumps(record)) for field, record in self.records[key].items())

    def prune(self):
        return prune_tron_notifications(self.store, finished_before=self.cutoff, now=self.now)

    def notice(self, identifier, **fields):
        source_id = 42 + identifier
        self.records[self.notifications][str(identifier)] = {
            "id": identifier, "subscription_id": 12, "kind": "transfer", "source_id": source_id,
            "status": "sent", "finished_at": self.old, **fields,
        }
        self.records[self.notification_index][f"12:transfer:{source_id}"] = {"id": identifier}

    def test_pruning_a_source_also_removes_only_its_bark_task(self):
        self.notice(1)
        self.notice(2, status="pending", finished_at=None)
        self.records[self.bark] = {"1": {"id": 1}, "2": {"id": 2}}
        self.assertEqual(self.prune(), (1, 0))
        self.pipeline.hdel.assert_any_call(self.bark, "1")
        self.pipeline.zrem.assert_any_call("retention:tron:v1:bark_notifications:due", f"{1:020d}")

    def test_removes_old_finished_records_and_due_members_but_preserves_dedupe(self):
        self.notice(1)
        self.notice(2, status="failed")
        self.notice(3, status="cancelled")
        self.notice(4, status="pending", created_at=self.old, lease_id="active-lease", finished_at=None)
        self.notice(5, finished_at=self.cutoff.isoformat())
        self.notice(6, lease_until=self.now.isoformat())
        self.notice(7, created_at=self.old, finished_at=None)
        self.notice(8, finished_at="2026-01-01T00:00:00")
        self.notice(9, id=10)
        self.notice(10, status="pending", created_at=self.old, finished_at=None)
        self.records[self.bot_retries] = {
            "1": {"retry_at": self.now.isoformat()},
            "2": {"retry_at": (self.now + timedelta(seconds=30)).isoformat()},
            "3": {"retry_at": "invalid"},
            "unrecognized": {"retry_at": self.old},
        }

        self.assertEqual(self.prune(), (3, 1))
        self.assertEqual(self.pipeline.hdel.call_args_list, [
            call(self.notifications, "1", "2", "3"), call(self.bot_retries, "1"),
        ])
        self.pipeline.zrem.assert_called_once_with(self.due, *(f"{key:020d}" for key in (1, 2, 3)))
        self.assertEqual(self.client.hscan_iter.call_args_list, [
            call(self.notifications, count=100), call(self.bot_retries, count=100),
        ])
        self.assertEqual(self.pipeline.execute.call_count, 2)

        duplicate = {"subscription_id": 12, "kind": "transfer", "source_id": 43}
        self.assertEqual(self.store.atomic(lambda txn: queue_notifications(txn, [duplicate])), 0)
        self.pipeline.hset.assert_not_called()

    def test_keeps_finished_notice_with_missing_or_mismatched_dedupe_entry(self):
        self.notice(1)
        self.notice(2)
        self.notice(3, source_id=False)
        del self.records[self.notification_index]["12:transfer:43"]
        self.records[self.notification_index]["12:transfer:44"]["id"] = 999

        self.assertEqual(self.prune(), (0, 0))
        self.pipeline.hdel.assert_not_called()
        self.pipeline.zrem.assert_not_called()

    def test_grouped_notice_is_pruned_only_after_all_indexes_match(self):
        self.notice(1, asset_event_ids=[43, 57])
        self.assertEqual(self.prune(), (0, 0))
        self.records[self.notification_index]["12:transfer:57"] = {"id": 1}
        self.assertEqual(self.prune(), (1, 0))

    def test_watch_conflict_rechecks_concurrent_backoff_extension(self):
        self.records[self.bot_retries] = {"1": {"retry_at": self.old}}

        def extend_cooldown():
            self.records[self.bot_retries]["1"]["retry_at"] = (self.now + timedelta(seconds=60)).isoformat()
            self.pipeline.execute.side_effect = None
            raise WatchError()

        self.pipeline.execute.side_effect = extend_cooldown
        self.assertEqual(self.prune(), (0, 0))
        self.assertEqual(self.pipeline.execute.call_count, 2)
        self.pipeline.hdel.assert_called_once_with(self.bot_retries, "1")

    def test_uses_bounded_write_batches_and_ignores_rows_already_removed_by_another_run(self):
        for identifier in range(1, 6):
            self.notice(identifier)
        self.client.hscan_iter.side_effect = [
            list(self.scan(self.notifications, count=2)), [],
        ]
        del self.records[self.notifications]["4"]

        with patch("botcore.tron.notification_retention._BATCH_SIZE", 2):
            self.assertEqual(self.prune(), (4, 0))
        self.assertEqual(self.pipeline.hdel.call_args_list, [
            call(self.notifications, "1", "2"), call(self.notifications, "3"), call(self.notifications, "5"),
        ])

    def test_command_default_uses_thirty_days_and_initialized_store(self):
        self.notice(1)
        self.notice(2, finished_at=self.cutoff.isoformat())
        output = StringIO()
        with (
            patch("botcore.management.commands.prune_tron_notifications.get_tron_store", return_value=self.store) as load,
            patch("botcore.management.commands.prune_tron_notifications.timezone.now", return_value=self.now),
        ):
            call_command("prune_tron_notifications", stdout=output)
        load.assert_called_once_with()
        self.pipeline.hdel.assert_called_once_with(self.notifications, "1")
        self.assertIn("已清理 1 条已结束通知和 0 条过期机器人退避。", output.getvalue())

    def test_command_disallows_nonpositive_days_before_opening_redis(self):
        with (
            patch("botcore.management.commands.prune_tron_notifications.get_tron_store") as load,
            self.assertRaisesMessage(CommandError, "--days 必须为正整数"),
        ):
            call_command("prune_tron_notifications", "--days", "0")
        load.assert_not_called()

    def test_command_redacts_scan_connection_failure(self):
        self.client.hscan_iter.side_effect = ConnectionError("synthetic-redis-password")
        with (
            patch("botcore.management.commands.prune_tron_notifications.get_tron_store", return_value=self.store),
            self.assertRaisesMessage(CommandError, "无法连接 TRON Redis") as result,
        ):
            call_command("prune_tron_notifications")
        self.assertNotIn("synthetic-redis-password", str(result.exception))
