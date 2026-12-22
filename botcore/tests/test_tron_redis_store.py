import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, call, patch

from django.test import SimpleTestCase, override_settings
from redis.exceptions import AuthenticationError, ConnectionError, NoPermissionError, ResponseError, TimeoutError, WatchError

from botcore.tron.redis_store import TronRedisDiagnostic, TronRedisStore, TronRedisUnavailable, _open_store, get_tron_store


class TronRedisStoreTests(SimpleTestCase):
    def setUp(self):
        self.client = MagicMock()
        self.pipeline = self.client.pipeline.return_value.__enter__.return_value
        self.pipeline.hget.return_value = None
        self.pipeline.type.return_value = "none"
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
        keys = [
            f"{self.prefix}:records:events", f"{self.prefix}:records:cursor",
            f"{self.prefix}:records:notifications", f"{self.prefix}:sequences",
            f"{self.prefix}:notifications:due",
        ]
        self.assertEqual(
            [entry for entry in self.pipeline.method_calls if entry[0] in {"watch", "type", "multi"}],
            [call.watch(f"{self.prefix}:revision"), call.watch(*keys),
             *(call.type(key) for key in keys), call.multi()],
        )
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

    def test_read_only_transaction_retries_when_a_watched_collection_changes(self):
        self.pipeline.hget.side_effect = [
            '{"count":0,"blocked":false}',
            '{"count":1,"blocked":false}',
        ]
        self.pipeline.execute.side_effect = [WatchError(), []]
        observations = []

        def inspect(transaction):
            record = transaction.get("recharge_check_meta", "unresolved_errors")
            observations.append(record)
            return record

        result = self.store.atomic(inspect)

        key = f"{self.prefix}:records:recharge_check_meta"
        self.assertEqual(result, {"count": 1, "blocked": False})
        self.assertEqual(observations, [
            {"count": 0, "blocked": False}, {"count": 1, "blocked": False},
        ])
        self.pipeline.watch.assert_any_call(key)
        self.assertEqual(self.pipeline.execute.call_count, 2)

    def test_constant_time_count_retries_when_watched_members_change(self):
        self.pipeline.hget.side_effect = [
            '{"version":2,"blocked":false}',
            '{"version":2,"blocked":false}',
        ]
        self.pipeline.hlen.side_effect = [0, 1]
        self.pipeline.execute.side_effect = [WatchError(), []]
        observations = []

        def inspect(transaction):
            index = transaction.get("recharge_check_meta", "unresolved_errors")
            count = transaction.count("recharge_check_errors")
            observations.append((index, count))
            return bool(index["blocked"] or count)

        self.assertTrue(self.store.atomic(inspect))

        members_key = f"{self.prefix}:records:recharge_check_errors"
        self.assertEqual(observations, [
            ({"version": 2, "blocked": False}, 0),
            ({"version": 2, "blocked": False}, 1),
        ])
        self.pipeline.watch.assert_any_call(members_key)
        self.assertEqual(self.pipeline.execute.call_count, 2)

    def test_lost_exec_ack_returns_original_result_if_its_revision_is_visible(self):
        def lose_ack():
            _, revision = self.pipeline.set.call_args.args
            self.client.get.return_value = revision
            raise WatchError() from ConnectionError("模拟连接断开")

        def advance(transaction):
            transaction.put("cursor", "mainnet", {"next_block": 11})
            return {"scanned": 1}

        callback = MagicMock(side_effect=advance)
        self.pipeline.execute.side_effect = lose_ack
        self.assertEqual(self.store.atomic(callback), {"scanned": 1})
        callback.assert_called_once()
        self.pipeline.execute.assert_called_once_with()
        self.client.get.assert_called_once_with(f"{self.prefix}:revision")

    def test_lost_exec_ack_with_other_revision_does_not_rerun_the_callback(self):
        def lose_ack():
            try:
                raise TimeoutError("模拟网络超时")
            except TimeoutError:
                raise WatchError()

        self.client.get.return_value = "another-transaction"
        self.pipeline.execute.side_effect = lose_ack
        callback = MagicMock(side_effect=lambda txn: txn.put("cursor", "mainnet", {"next_block": 11}))

        with self.assertRaisesMessage(TronRedisUnavailable, "无法确认 TRON Redis 事务的提交结果"):
            self.store.atomic(callback)
        callback.assert_called_once()
        self.pipeline.execute.assert_called_once_with()
        self.client.get.assert_called_once_with(f"{self.prefix}:revision")

    def test_lost_exec_ack_with_failed_confirmation_stays_unconfirmed(self):
        self.pipeline.execute.side_effect = TimeoutError("synthetic private detail")
        self.client.get.side_effect = ConnectionError("redis://synthetic-secret@example.test")
        callback = MagicMock(side_effect=lambda txn: txn.put("cursor", "mainnet", {"next_block": 11}))

        with self.assertRaises(TronRedisUnavailable) as raised:
            self.store.atomic(callback)

        self.assertEqual(raised.exception.diagnostic, TronRedisDiagnostic.UNCONFIRMED)
        self.assertNotIn("synthetic-secret", str(raised.exception))
        callback.assert_called_once()
        self.pipeline.execute.assert_called_once()
        self.client.get.assert_called_once_with(f"{self.prefix}:revision")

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

    def test_wrong_type_event_hash_aborts_before_writing_progress(self):
        event_key = f"{self.prefix}:records:events"
        self.pipeline.type.side_effect = lambda key: "string" if key == event_key else "hash"

        def commit(transaction):
            transaction.put("cursor", "mainnet", {"next_block": 11})
            transaction.put("events", 1, {"id": 1})

        with self.assertRaisesMessage(TronRedisUnavailable, "存储键类型异常"):
            self.store.atomic(commit)
        self.pipeline.multi.assert_not_called()
        self.pipeline.hset.assert_not_called()
        self.pipeline.execute.assert_not_called()

    def test_wrong_type_due_index_aborts_before_writing_notifications_and_progress(self):
        due_key = f"{self.prefix}:notifications:due"
        self.pipeline.type.side_effect = lambda key: "hash" if key == due_key else b"hash"
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        def commit(transaction):
            transaction.put("cursor", "mainnet", {"next_block": 11})
            transaction.put("notifications", 1, {"status": "pending", "next_attempt_at": now.isoformat()})

        with self.assertRaisesMessage(TronRedisUnavailable, "存储键类型异常"):
            self.store.atomic(commit)
        self.pipeline.type.assert_any_call(due_key)
        self.pipeline.multi.assert_not_called()
        self.pipeline.hset.assert_not_called()
        self.pipeline.zadd.assert_not_called()
        self.pipeline.execute.assert_not_called()

    def test_bark_uses_independent_lease_and_due_index_in_the_same_commit(self):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        lease = now.replace(minute=1)
        record = {"status": "pending", "next_attempt_at": now.isoformat()}
        due_key = f"{self.prefix}:bark_notifications:due"
        member = "00000000000000000007"

        def commit(transaction):
            transaction.put("notifications", 7, record)
            transaction.put("bark_notifications", 7, {**record, "lease_until": lease.isoformat()})

        self.store.atomic(commit)
        self.pipeline.execute.assert_called_once_with()
        self.pipeline.zadd.assert_any_call(f"{self.prefix}:notifications:due", {member: now.timestamp()})
        self.pipeline.zadd.assert_any_call(due_key, {member: lease.timestamp()})
        self.client.zrangebyscore.return_value = [member]
        self.assertEqual(self.store.due_bark_notifications(lease, 2), [7])
        self.client.zrangebyscore.assert_called_once_with(due_key, "-inf", lease.timestamp(), start=0, num=2)
        self.store.atomic(lambda txn: txn.put("bark_notifications", 7, {"status": "sent"}))
        self.pipeline.zrem.assert_called_once_with(due_key, member)
        self.store.atomic(lambda txn: txn.delete("bark_notifications", 7))
        self.pipeline.hdel.assert_called_once_with(f"{self.prefix}:records:bark_notifications", "7")

    def test_recharge_checks_commit_and_retire_separately_from_ordinary_notifications(self):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        due_key = f"{self.prefix}:recharge_checks:due"
        check_key = f"{self.prefix}:records:recharge_checks"
        member = "00000000000000000007"

        def commit(transaction):
            transaction.put("events", 7, {"id": 7})
            transaction.put("recharge_checks", 7, {"attempts": 0, "next_attempt_at": now.isoformat()})
            transaction.put("notifications", 7, {"status": "pending", "next_attempt_at": now.isoformat()})
            transaction.put("cursor", "mainnet", {"next_block": 11})

        self.store.atomic(commit)
        self.pipeline.execute.assert_called_once_with()
        self.pipeline.type.assert_any_call(due_key)
        self.pipeline.zadd.assert_any_call(due_key, {member: now.timestamp()})
        self.pipeline.zadd.assert_any_call(f"{self.prefix}:notifications:due", {member: now.timestamp()})
        self.client.zrangebyscore.return_value = [member]
        self.assertEqual(self.store.due_recharge_checks(now, 12), [7])
        self.client.zrangebyscore.assert_called_once_with(due_key, "-inf", now.timestamp(), start=0, num=12)
        self.store.atomic(lambda txn: txn.delete("recharge_checks", 7))
        self.pipeline.hdel.assert_called_once_with(check_key, "7")
        self.pipeline.zrem.assert_called_once_with(due_key, member)

    def test_wrong_type_recharge_index_aborts_before_committing_event_or_progress(self):
        due_key = f"{self.prefix}:recharge_checks:due"
        self.pipeline.type.side_effect = lambda key: "string" if key == due_key else "hash"

        def commit(transaction):
            transaction.put("cursor", "mainnet", {"next_block": 11})
            transaction.put("events", 7, {"id": 7})
            transaction.put("recharge_checks", 7, {"attempts": 0, "next_attempt_at": "2026-01-01T00:00:00+00:00"})

        with self.assertRaisesMessage(TronRedisUnavailable, "存储键类型异常"):
            self.store.atomic(commit)
        self.pipeline.multi.assert_not_called()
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

    def test_due_notifications_retain_only_safe_connection_diagnostic(self):
        self.client.zrangebyscore.side_effect = NoPermissionError("redis://synthetic-secret@example.test")
        with self.assertRaises(TronRedisUnavailable) as raised:
            self.store.due_notifications(datetime(2026, 1, 1, tzinfo=timezone.utc), 1)
        self.assertEqual(raised.exception.diagnostic, TronRedisDiagnostic.ACCESS_DENIED)
        self.assertNotIn("synthetic-secret", str(raised.exception))

    @override_settings(TRON_REDIS_URL="", REDIS_URL="")
    def test_missing_url_names_both_configuration_sources(self):
        with self.assertRaisesMessage(TronRedisUnavailable, "TRON_REDIS_URL 或 REDIS_URL"):
            get_tron_store()

    @override_settings(
        TRON_REDIS_URL="redis://example.test/0", TRON_REDIS_PREFIX="readiness-test",
    )
    @patch("botcore.tron.redis_store.Redis.from_url")
    def test_lazy_initialization_probe_distinguishes_redacted_failures(self, from_url):
        _open_store.cache_clear()
        self.addCleanup(_open_store.cache_clear)
        from_url.return_value = self.client
        for failure, expected in (
            (ConnectionError("synthetic-redis-secret"), "无法连接 TRON Redis"),
            (TimeoutError("synthetic-redis-secret"), "无法连接 TRON Redis"),
            (AuthenticationError("synthetic-redis-secret"), "TRON Redis 拒绝访问"),
            (NoPermissionError("synthetic-redis-secret"), "TRON Redis 拒绝访问"),
            (ResponseError("synthetic-redis-secret"), "无法读取 TRON Redis"),
        ):
            with self.subTest(error=type(failure).__name__):
                self.client.hget.side_effect = failure
                with self.assertRaisesMessage(TronRedisUnavailable, expected) as result:
                    get_tron_store()
                self.assertNotIn("synthetic-redis-secret", str(result.exception))
                self.assertTrue(result.exception.__suppress_context__)
        self.assertEqual(self.client.hget.call_args_list, [
            call("readiness-test:tron:v1:records:meta", "initialized"),
        ] * 5)

    @override_settings(TRON_REDIS_URL="redis://example.test/0", TRON_REDIS_PREFIX="isolated-test")
    @patch("botcore.tron.redis_store._open_store")
    def test_missing_initialization_is_only_allowed_for_import(self, open_store):
        open_store.return_value.get.return_value = None
        self.assertIs(get_tron_store(require_initialized=False), open_store.return_value)
        with self.assertRaisesMessage(TronRedisUnavailable, "尚未初始化"):
            get_tron_store()
        open_store.return_value.get.return_value = {"schema": 1}
        self.assertIs(get_tron_store(), open_store.return_value)

    @override_settings(TRON_REDIS_URL="redis://first.example.test/0", TRON_REDIS_PREFIX="cache-first")
    @patch("botcore.tron.redis_store.Redis.from_url", side_effect=lambda *args, **kwargs: MagicMock())
    def test_store_cache_selects_current_url_and_prefix(self, from_url):
        _open_store.cache_clear()
        self.addCleanup(_open_store.cache_clear)
        first = get_tron_store(require_initialized=False)
        with self.settings(TRON_REDIS_URL="redis://second.example.test/1", TRON_REDIS_PREFIX="cache-second"):
            second = get_tron_store(require_initialized=False)
            self.assertIsNot(first, second)
            self.assertEqual(second._prefix, "cache-second:tron:v1")

        self.assertIs(get_tron_store(require_initialized=False), first)
        self.assertEqual([invocation.args[0] for invocation in from_url.call_args_list], [
            "redis://first.example.test/0", "redis://second.example.test/1",
        ])
