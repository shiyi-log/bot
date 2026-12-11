import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, call, patch

from django.test import SimpleTestCase, override_settings
from redis.exceptions import ConnectionError, WatchError

from botcore.tron.redis_store import TronRedisStore, TronRedisUnavailable, get_tron_store


class TronRedisStoreTests(SimpleTestCase):
    def setUp(self):
        self.client = MagicMock()
        self.pipeline = self.client.pipeline.return_value.__enter__.return_value
        self.pipeline.hget.return_value = None
        self.store = TronRedisStore(self.client, "isolated-test")
        self.prefix = "isolated-test:tron:v1"

    def test_commits_progress_and_outbox_in_one_transaction(self):
        next_attempt = datetime(2026, 1, 1, 1, tzinfo=timezone.utc)
        lease_end = datetime(2026, 1, 1, 2, tzinfo=timezone.utc)

        def commit(transaction):
            transaction.reserve_id("events", 9)
            identifier = transaction.next_id("events")
            transaction.put("events", identifier, {"id": identifier})
            transaction.put("cursor", "mainnet", {"next_block": 11})
            transaction.put("notifications", 7, {
                "status": "pending", "next_attempt_at": next_attempt.isoformat(), "lease_until": lease_end.isoformat(),
            })
            self.assertEqual(transaction.get("events", identifier), {"id": 10})
            self.pipeline.execute.assert_not_called()
            return identifier

        self.assertEqual(self.store.atomic(commit), 10)
        self.pipeline.watch.assert_called_once_with(f"{self.prefix}:revision")
        self.pipeline.multi.assert_called_once_with()
        self.pipeline.execute.assert_called_once_with()
        self.pipeline.hset.assert_any_call(
            f"{self.prefix}:sequences", mapping={"events": 10},
        )
        self.pipeline.hset.assert_any_call(
            f"{self.prefix}:records:cursor", mapping={"mainnet": '{"next_block":11}'},
        )
        self.pipeline.zadd.assert_called_once_with(
            f"{self.prefix}:notifications:due", {"00000000000000000007": lease_end.timestamp()},
        )

    def test_rebuilds_planned_writes_from_fresh_cursor_after_watch_conflict(self):
        self.pipeline.hget.side_effect = [
            '{"next_block":10}', '{"next_block":11}',
        ]
        self.pipeline.execute.side_effect = [WatchError(), []]

        def advance(transaction):
            cursor = transaction.get("cursor", "mainnet")
            transaction.put("cursor", "mainnet", {"next_block": cursor["next_block"] + 1})
            return cursor["next_block"]

        self.assertEqual(self.store.atomic(advance), 11)
        key = f"{self.prefix}:records:cursor"
        self.assertEqual(self.pipeline.hset.call_args_list, [
            call(key, mapping={"mainnet": '{"next_block":11}'}),
            call(key, mapping={"mainnet": '{"next_block":12}'}),
        ])

    def test_callback_failure_leaves_event_and_cursor_unwritten(self):
        def fail(transaction):
            transaction.put("events", 1, {"id": 1})
            transaction.put("cursor", "mainnet", {"next_block": 11})
            raise ValueError("模拟解析失败")

        with self.assertRaisesMessage(ValueError, "模拟解析失败"):
            self.store.atomic(fail)
        self.pipeline.multi.assert_not_called()
        self.pipeline.hset.assert_not_called()
        self.pipeline.execute.assert_not_called()

    def test_runtime_transaction_rechecks_initialization_after_store_was_opened(self):
        store = TronRedisStore(self.client, "isolated-test", require_initialized=True)
        callback = MagicMock()
        with self.assertRaisesMessage(TronRedisUnavailable, "尚未初始化"):
            store.atomic(callback)
        self.pipeline.watch.assert_called_once_with(
            f"{self.prefix}:revision", f"{self.prefix}:records:meta",
        )
        callback.assert_not_called()
        self.pipeline.multi.assert_not_called()

    def test_terminal_notification_leaves_due_index_but_keeps_history(self):
        self.store.atomic(lambda transaction: transaction.put("notifications", 5, {"status": "sent"}))
        self.pipeline.zrem.assert_called_once_with(
            f"{self.prefix}:notifications:due", "00000000000000000005",
        )
        self.pipeline.hset.assert_called_once_with(
            f"{self.prefix}:records:notifications", mapping={"5": '{"status":"sent"}'},
        )
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.client.zrangebyscore.return_value = ["00000000000000000010"]
        self.assertEqual(self.store.due_notifications(now, 1), [10])
        self.client.zrangebyscore.assert_called_once_with(
            f"{self.prefix}:notifications:due", "-inf", now.timestamp(), start=0, num=1,
        )

    def test_reads_are_decoded_and_redis_error_text_is_redacted(self):
        collection = f"{self.prefix}:records:events"
        self.client.hvals.return_value = [json.dumps({"id": 1, "label": "测试"})]
        self.assertEqual(self.store.records("events"), [{"id": 1, "label": "测试"}])
        self.client.hvals.assert_called_once_with(collection)
        self.client.hget.side_effect = ConnectionError("redis://test-secret@example.test")
        with self.assertRaises(TronRedisUnavailable) as result:
            self.store.get("events", 1)
        self.assertNotIn("test-secret", str(result.exception))

    @override_settings(TRON_REDIS_URL="redis://example.test/0", TRON_REDIS_PREFIX="isolated-test")
    @patch("botcore.tron.redis_store._open_store")
    def test_missing_initialization_is_only_allowed_for_import(self, open_store):
        open_store.return_value.get.return_value = None
        self.assertIs(get_tron_store(require_initialized=False), open_store.return_value)
        with self.assertRaisesMessage(TronRedisUnavailable, "尚未初始化"):
            get_tron_store()
        open_store.return_value.get.return_value = {"schema": 1}
        self.assertIs(get_tron_store(), open_store.return_value)
