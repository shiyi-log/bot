"""验证自动充值的区块筛选、待核对队列和重启恢复。"""

from copy import deepcopy
from datetime import timedelta
from threading import Event, Thread
from unittest.mock import Mock, patch

from django.db import DatabaseError
from django.test import TestCase
from django.utils import timezone

from botcore.commerce.chain_receipts import (
    begin_recharge_check,
    clear_recharge_check_error,
    clear_recharge_sweep_failure,
    due_recharge_checks,
    finish_recharge_check,
    has_recharge_sweep_failure,
    has_unresolved_recharge_check_errors,
    mark_recharge_sweep_failure,
    recharge_sweep_failure_state,
    retry_recharge_check,
    set_recharge_check_error,
)
from botcore.commerce.recharge_checks import process_recharge_checks
from botcore.commerce.models import ShopAccount
from botcore.commerce.recharges import ShopReceivingAddress, ShopRechargeRequest
from botcore.models import TelegramBot, TelegramUser
from botcore.tests.test_tron_notification_events import (
    RECIPIENT_HEX, FakeTransferBlockProvider, native_transfer, usdt_transfer,
)
from botcore.tests.tron_store_fake import MemoryTronStore, _MemoryTransaction
from botcore.tron.addresses import hex_to_address
from botcore.tron.confirmed_receipts import UnmatchedReceipt
from botcore.tron.providers import TronRateLimited
from botcore.tron.redis_store import TronRedisUnavailable
from botcore.tron.scan_cursor import load_scan_cursor
from botcore.tron.scanner import scan_blocks


class RechargeCheckTests(TestCase):
    amount = 1_000_100
    tx_id = "ab" * 32

    def setUp(self):
        self.store = MemoryTronStore()
        self.start = timezone.now().replace(microsecond=0) - timedelta(minutes=40)
        self.end = self.start + timedelta(minutes=30)
        bot = TelegramBot.objects.create(name="收款", telegram_id=101, enabled=True)
        user = TelegramUser.objects.create(telegram_id=201)
        account = ShopAccount.objects.create(bot=bot, telegram_bot_id=101, user=user)
        self.address = ShopReceivingAddress.objects.create(
            bot=bot, telegram_bot_id=101, address=hex_to_address(RECIPIENT_HEX),
        )
        with patch("django.utils.timezone.now", return_value=self.start):
            self.order = ShopRechargeRequest.objects.create(
                account=account, receiving_address=self.address.address, currency="TRX", requested_amount_sun=1_000_000,
                expected_amount_sun=self.amount, expires_at=self.end, status=ShopRechargeRequest.Status.EXPIRED,
            )
        self.transfer = {**native_transfer(amount=self.amount), "txID": self.tx_id.upper()}
        self.block = FakeTransferBlockProvider(self.transfer, self.start)

    def due(self, *, now=None, limit=10):
        return due_recharge_checks(self.store, now=now or timezone.now(), limit=limit)

    def test_stale_sweep_failure_clear_preserves_a_new_marker(self):
        revision = "network-generation-1"
        mark_recharge_sweep_failure(self.store, revision, "TimeoutError")
        failed, observed_token = recharge_sweep_failure_state(self.store, revision)
        self.assertTrue(failed)
        self.assertIsNotNone(observed_token)

        new_token = mark_recharge_sweep_failure(self.store, revision, "ConnectionError")
        clear_recharge_sweep_failure(self.store, revision, observed_token)

        failed, current_token = recharge_sweep_failure_state(self.store, revision)
        self.assertTrue(failed)
        self.assertEqual(current_token, new_token)

    def test_sweep_failure_markers_are_isolated_by_network_revision(self):
        revision_a = "network-generation-a"
        revision_b = "network-generation-b"

        token_a = mark_recharge_sweep_failure(self.store, revision_a, "TimeoutError")
        token_b = mark_recharge_sweep_failure(self.store, revision_b, "ConnectionError")
        clear_recharge_sweep_failure(self.store, revision_a, token_a)

        self.assertEqual(recharge_sweep_failure_state(self.store, revision_a), (False, None))
        self.assertEqual(recharge_sweep_failure_state(self.store, revision_b), (True, token_b))

    def test_old_revision_marker_cannot_hide_new_revision_failure(self):
        revision_a = "network-generation-a"
        revision_b = "network-generation-b"

        token_b = mark_recharge_sweep_failure(self.store, revision_b, "ConnectionError")
        token_a = mark_recharge_sweep_failure(self.store, revision_a, "TimeoutError")

        self.assertTrue(has_recharge_sweep_failure(self.store, revision_b))
        clear_recharge_sweep_failure(self.store, revision_a, token_a)
        self.assertEqual(recharge_sweep_failure_state(self.store, revision_b), (True, token_b))

    def test_legacy_sweep_failure_is_cleared_after_successful_probe(self):
        revision = "legacy-network-generation"
        self.store.atomic(lambda txn: txn.put(
            "recharge_check_meta", "sweep_failure",
            {"revision": revision, "reason": "TimeoutError"},
        ))

        failed, token = recharge_sweep_failure_state(self.store, revision)
        self.assertTrue(failed)
        self.assertEqual(token, "")
        clear_recharge_sweep_failure(self.store, revision, token)
        self.assertEqual(recharge_sweep_failure_state(self.store, revision), (False, None))

    def test_new_sweep_failure_without_token_stays_fail_closed(self):
        revision = "network-generation-malformed"
        self.store.atomic(lambda txn: txn.put(
            "recharge_sweep_failures", revision,
            {"revision": revision, "reason": "TimeoutError"},
        ))

        self.assertEqual(recharge_sweep_failure_state(self.store, revision), (True, None))
        clear_recharge_sweep_failure(self.store, revision, "")
        self.assertEqual(recharge_sweep_failure_state(self.store, revision), (True, None))
        self.assertIsNotNone(self.store.get("recharge_sweep_failures", revision))

    def test_legacy_sweep_failure_from_another_revision_is_ignored(self):
        self.store.atomic(lambda txn: txn.put(
            "recharge_check_meta", "sweep_failure",
            {"revision": "old-network-generation", "reason": "TimeoutError"},
        ))

        self.assertEqual(
            recharge_sweep_failure_state(self.store, "new-network-generation"),
            (False, None),
        )

    def test_new_sweep_failure_with_mismatched_revision_stays_blocked(self):
        self.store.atomic(lambda txn: txn.put(
            "recharge_sweep_failures", "network-generation-a",
            {"revision": "network-generation-b", "reason": "TimeoutError", "token": "bad"},
        ))

        self.assertEqual(
            recharge_sweep_failure_state(self.store, "network-generation-a"),
            (True, None),
        )

    def test_sweep_failure_lookup_reads_new_and_legacy_keys_in_one_transaction(self):
        revision = "legacy-network-generation"
        token = "migrating-token"
        self.store.atomic(lambda txn: txn.put(
            "recharge_check_meta", "sweep_failure",
            {"revision": revision, "reason": "TimeoutError", "token": token},
        ))

        # 若读取先看到新键为空，迁移随后删除旧键，两个独立读取会漏掉故障。
        # 这里确认查找过程通过同一个受监视事务读取两个兼容位置。
        with patch.object(self.store, "get", side_effect=AssertionError("lookup escaped transaction")):
            self.assertEqual(recharge_sweep_failure_state(self.store, revision), (True, token))

    def test_corrupt_inflight_index_cannot_be_overwritten_by_new_check(self):
        now = timezone.now()
        self.store.atomic(lambda txn: txn.put(
            "recharge_checks", 1,
            {"id": 1, "attempts": 0, "next_attempt_at": now.isoformat()},
        ))
        self.store.atomic(lambda txn: txn.put(
            "recharge_check_meta", "inflight_checks",
            {"items": [{"id": "bad", "started_at": now.isoformat()}]},
        ))

        self.assertTrue(has_unresolved_recharge_check_errors(self.store))
        with self.assertRaisesMessage(TronRedisUnavailable, "在途索引损坏"):
            begin_recharge_check(self.store, 1, started_at=now)
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))
        self.assertEqual(
            self.store.get("recharge_check_meta", "inflight_checks"),
            {"items": [{"id": "bad", "started_at": now.isoformat()}]},
        )

    def test_scan_and_check_commit_together_and_do_not_requeue_after_completion(self):
        load_scan_cursor(self.store, 100)
        with patch.object(self.store, "_commit", side_effect=RuntimeError("模拟提交失败")):
            with self.assertRaisesRegex(RuntimeError, "模拟提交失败"):
                scan_blocks(self.block, store=self.store)
        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 100)
        self.assertFalse(self.store.records("events"))
        self.assertFalse(self.due())
        scan_blocks(self.block, store=self.store)
        event, = self.due()
        self.assertEqual(self.store.get("events", event["id"]), event)
        self.assertEqual(self.due(), [event])
        self.assertEqual(self.due(limit=0), [])
        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 101)
        finish_recharge_check(self.store, event["id"])
        finish_recharge_check(self.store, event["id"])
        retry_recharge_check(self.store, event["id"], now=timezone.now())
        self.block.height += 1
        self.transfer["txID"] = self.tx_id
        scan_blocks(self.block, store=self.store)
        self.assertFalse(self.due())
        self.assertEqual(self.store.records("events"), [event])
        self.assertEqual(self.store.get("events_by_tx", self.tx_id), {"event_ids": [event["id"]]})

    def test_delayed_verification_retains_tasks_with_capped_backoff_and_does_not_starve_later_events(self):
        load_scan_cursor(self.store, 100)
        self.block.block["transactions"].append({**self.transfer, "txID": "cd" * 32})
        scan_blocks(self.block, store=self.store)
        now = timezone.now()
        first, second = self.due(now=now)
        self.assertEqual(self.due(now=now, limit=1), [first])
        for seconds in (15, 30, 60, 120, 240, 300, 300):
            retry_recharge_check(self.store, first["id"], now=now)
            retry_recharge_check(self.store, first["id"], now=now)
            self.assertEqual(self.due(now=now + timedelta(seconds=seconds - 1)), [second])
            now += timedelta(seconds=seconds)
            self.assertEqual(self.due(now=now), [second, first])

    def test_unconfirmed_receipt_uses_short_pending_backoff(self):
        load_scan_cursor(self.store, 100)
        scan_blocks(self.block, store=self.store)
        event, = self.due()
        now = timezone.now()

        retry_recharge_check(self.store, event["id"], now=now, pending=True)
        self.assertEqual(self.due(now=now + timedelta(seconds=2)), [])
        self.assertEqual(self.due(now=now + timedelta(seconds=3)), [event])
        retry_recharge_check(self.store, event["id"], now=now + timedelta(seconds=3), pending=True)
        self.assertEqual(self.due(now=now + timedelta(seconds=7)), [])
        self.assertEqual(self.due(now=now + timedelta(seconds=8)), [event])

    def test_pending_backoff_keeps_a_separate_counter_after_network_failures(self):
        load_scan_cursor(self.store, 100)
        scan_blocks(self.block, store=self.store)
        event, = self.due()
        now = timezone.now()

        for delay in (15, 30, 60):
            retry_recharge_check(self.store, event["id"], now=now)
            now += timedelta(seconds=delay)
        record = self.store.get("recharge_checks", event["id"])
        self.assertEqual(record["attempts"], 3)

        retry_recharge_check(self.store, event["id"], now=now, pending=True)
        record = self.store.get("recharge_checks", event["id"])
        self.assertEqual(record["attempts"], 3)
        self.assertEqual(record["pending_attempts"], 1)
        self.assertEqual(record["next_attempt_at"], (now + timedelta(seconds=3)).isoformat())

    def test_legacy_retry_record_blocks_until_a_successful_lookup_is_persisted(self):
        now = timezone.now()
        self.store.atomic(lambda txn: txn.put("recharge_checks", 1, {
            "id": 1, "attempts": 1, "next_attempt_at": now.isoformat(),
        }))
        self.store.atomic(lambda txn: txn.put("recharge_checks", 2, {
            "id": 2, "attempts": 0, "check_path_error": "false", "next_attempt_at": now.isoformat(),
        }))
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))
        set_recharge_check_error(self.store, 1, False)
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_error_index_is_used_after_legacy_initialization(self):
        now = timezone.now()
        self.store.atomic(lambda txn: txn.put("recharge_checks", 1, {
            "id": 1, "attempts": 1, "next_attempt_at": now.isoformat(),
        }))
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))
        with patch.object(self.store, "records", side_effect=AssertionError("unexpected full scan")):
            self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_large_error_index_uses_constant_time_membership_after_one_migration_scan(self):
        now = timezone.now()
        self.store.atomic(lambda txn: [
            txn.put("recharge_checks", identifier, {
                "id": identifier, "attempts": 1, "next_attempt_at": now.isoformat(),
            })
            for identifier in range(1, 1001)
        ])

        self.assertTrue(has_unresolved_recharge_check_errors(self.store))
        self.assertEqual(
            self.store.get("recharge_check_meta", "unresolved_errors"),
            {"version": 2, "blocked": False},
        )
        self.assertEqual(len(self.store.records("recharge_check_errors")), 1000)
        with patch.object(self.store, "records", side_effect=AssertionError("indexed lookup scanned tasks")):
            self.assertTrue(has_unresolved_recharge_check_errors(self.store))
            set_recharge_check_error(self.store, 1, True)
            set_recharge_check_error(self.store, 1, True)
            set_recharge_check_error(self.store, 2, False)
            set_recharge_check_error(self.store, 2, False)
            self.assertIsNotNone(self.store.get("recharge_check_errors", 1))
            self.assertIsNone(self.store.get("recharge_check_errors", 2))

    def test_old_error_index_migrates_to_membership_collection_on_read(self):
        self.store.atomic(lambda txn: (
            txn.put("recharge_check_meta", "unresolved_errors", {"ids": [1, 2, 3], "blocked": False}),
            txn.put("recharge_checks", 1, {"id": 1, "attempts": 1}),
            txn.put("recharge_checks", 2, {"id": 2, "attempts": 1}),
            txn.put("recharge_checks", 3, {"id": 3, "attempts": 1}),
        ))
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))
        self.assertEqual(
            self.store.get("recharge_check_meta", "unresolved_errors"),
            {"version": 2, "blocked": False},
        )
        self.assertEqual(len(self.store.records("recharge_check_errors")), 3)

    def test_legacy_error_index_migration_removes_cleared_member_atomically(self):
        now = timezone.now()
        self.store.atomic(lambda txn: (
            txn.put("recharge_check_meta", "unresolved_errors", {"ids": [1, 2], "blocked": False}),
            txn.put("recharge_checks", 1, {
                "id": 1, "attempts": 1, "check_path_error": True,
                "next_attempt_at": now.isoformat(),
            }),
            txn.put("recharge_checks", 2, {
                "id": 2, "attempts": 1, "check_path_error": True,
                "next_attempt_at": now.isoformat(),
            }),
        ))

        set_recharge_check_error(self.store, 1, False)

        self.assertEqual(
            self.store.get("recharge_check_meta", "unresolved_errors"),
            {"version": 2, "blocked": False},
        )
        self.assertIsNone(self.store.get("recharge_check_errors", 1))
        self.assertEqual(self.store.get("recharge_check_errors", 2), {"id": 2})
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_first_incremental_error_index_update_preserves_legacy_attempts(self):
        now = timezone.now()
        self.store.atomic(lambda txn: txn.put("recharge_checks", 1, {
            "id": 1, "attempts": 1, "next_attempt_at": now.isoformat(),
        }))
        self.store.atomic(lambda txn: txn.put("recharge_checks", 2, {
            "id": 2, "attempts": 0, "next_attempt_at": now.isoformat(),
        }))

        set_recharge_check_error(self.store, 2, True)
        self.assertEqual(
            self.store.get("recharge_check_meta", "unresolved_errors"),
            {"version": 2, "blocked": False},
        )
        set_recharge_check_error(self.store, 2, False)
        self.assertEqual(
            self.store.get("recharge_check_meta", "unresolved_errors"),
            {"version": 2, "blocked": False},
        )
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_first_incremental_finish_preserves_legacy_attempts(self):
        now = timezone.now()
        self.store.atomic(lambda txn: txn.put("recharge_checks", 1, {
            "id": 1, "attempts": 1, "next_attempt_at": now.isoformat(),
        }))
        self.store.atomic(lambda txn: txn.put("recharge_checks", 2, {
            "id": 2, "attempts": 0, "next_attempt_at": now.isoformat(),
        }))

        finish_recharge_check(self.store, 2)

        self.assertEqual(
            self.store.get("recharge_check_meta", "unresolved_errors"),
            {"version": 2, "blocked": False},
        )
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_initialization_readback_failure_remains_fail_closed(self):
        now = timezone.now()
        self.store.atomic(lambda txn: txn.put("recharge_checks", 1, {
            "id": 1, "attempts": 1, "next_attempt_at": now.isoformat(),
        }))
        original_get = self.store.get
        reads = iter((None, None))

        def read_once(collection, key):
            if collection == "recharge_check_meta" and key == "unresolved_errors":
                return next(reads)
            return original_get(collection, key)

        with patch.object(self.store, "get", side_effect=read_once):
            self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_concurrent_initialization_preserves_existing_blocked_marker(self):
        corrupt = {"ids": [], "blocked": "invalid"}
        self.store.atomic(lambda txn: txn.put(
            "recharge_check_meta", "unresolved_errors", corrupt,
        ))
        original_atomic = self.store.atomic
        observations = []

        def conflict_then_retry(callback):
            stale_txn = _MemoryTransaction(deepcopy(self.store._rows), self.store._sequences.copy())
            observations.append(callback(stale_txn))
            # 另一个初始化事务已将损坏索引迁移为 fail-closed 状态。
            original_atomic(lambda txn: txn.put(
                "recharge_check_meta", "unresolved_errors", {"version": 2, "blocked": True},
            ))
            return original_atomic(callback)

        with patch.object(self.store, "atomic", side_effect=conflict_then_retry):
            self.assertTrue(has_unresolved_recharge_check_errors(self.store))
        self.assertEqual(observations, [True])
        self.assertEqual(
            self.store.get("recharge_check_meta", "unresolved_errors"),
            {"version": 2, "blocked": True},
        )

    def test_legacy_initialization_reads_records_inside_atomic_transaction(self):
        now = timezone.now()
        self.store.atomic(lambda txn: txn.put("recharge_checks", 1, {
            "id": 1, "attempts": 1, "next_attempt_at": now.isoformat(),
        }))
        with patch.object(self.store, "records", side_effect=AssertionError("scan must be transactional")):
            self.assertTrue(has_unresolved_recharge_check_errors(self.store))
        self.assertEqual(
            self.store.get("recharge_check_meta", "unresolved_errors"),
            {"version": 2, "blocked": False},
        )

    def test_malformed_legacy_record_without_valid_id_remains_fail_closed(self):
        now = timezone.now()
        for value in ({"attempts": 1}, {"id": None, "attempts": 1}, {"id": "1", "attempts": 1}):
            with self.subTest(value=value):
                self.store = MemoryTronStore()
                self.store.atomic(lambda txn, value=value: txn.put(
                    "recharge_checks", 1, {**value, "next_attempt_at": now.isoformat()},
                ))
                self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_malformed_error_index_remains_fail_closed(self):
        for index in ([], {"ids": []}, {"ids": ["bad"], "blocked": False}, {"ids": [], "blocked": "false"}):
            with self.subTest(index=index):
                self.store = MemoryTronStore()
                self.store.atomic(lambda txn, index=index: txn.put(
                    "recharge_check_meta", "unresolved_errors", index,
                ))
                self.assertTrue(has_unresolved_recharge_check_errors(self.store))
                self.assertEqual(
                    self.store.get("recharge_check_meta", "unresolved_errors")["blocked"], True,
                )

    def test_database_lookup_failure_invalidates_readiness_before_retry(self):
        load_scan_cursor(self.store, 100)
        scan_blocks(self.block, store=self.store)
        event, = self.due()
        on_lookup_error = Mock()
        with patch(
            "botcore.commerce.recharge_checks.verify_confirmed_receipt",
            side_effect=DatabaseError("database offline"),
        ):
            counts = process_recharge_checks(self.block, self.store, on_lookup_error=on_lookup_error)
        self.assertEqual(counts["failed"], 1)
        on_lookup_error.assert_called_once()
        self.assertTrue(self.store.get("recharge_checks", event["id"])["check_path_error"])
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_lookup_error_is_persisted_when_heartbeat_callback_fails(self):
        load_scan_cursor(self.store, 100)
        scan_blocks(self.block, store=self.store)
        event, = self.due()

        def failed_heartbeat(_error):
            raise DatabaseError("心跳数据库暂不可用")

        with patch(
            "botcore.commerce.recharge_checks.verify_confirmed_receipt",
            side_effect=OSError("节点离线"),
        ):
            counts = process_recharge_checks(
                self.block, self.store, on_lookup_error=failed_heartbeat,
            )

        self.assertEqual(counts["failed"], 1)
        self.assertTrue(self.store.get("recharge_checks", event["id"])["check_path_error"])
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_rate_limit_stops_batch_when_heartbeat_callback_fails(self):
        load_scan_cursor(self.store, 100)
        self.block.block["transactions"].append({**self.transfer, "txID": "cd" * 32})
        scan_blocks(self.block, store=self.store)
        first, second = self.due()

        def failed_heartbeat(_error):
            raise DatabaseError("心跳数据库暂不可用")

        with patch(
            "botcore.commerce.recharge_checks.verify_confirmed_receipt",
            side_effect=TronRateLimited(30),
        ) as verify:
            counts = process_recharge_checks(
                self.block, self.store, on_lookup_error=failed_heartbeat,
            )

        verify.assert_called_once()
        self.assertEqual(counts["failed"], 1)
        self.assertTrue(self.store.get("recharge_checks", first["id"])["check_path_error"])
        self.assertFalse(self.store.get("recharge_checks", second["id"]).get("check_path_error", False))
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_stopping_after_lookup_releases_claim_without_clearing_existing_error(self):
        load_scan_cursor(self.store, 100)
        scan_blocks(self.block, store=self.store)
        event, = self.due()
        retry_recharge_check(
            self.store, event["id"], now=timezone.now(), check_path_error=True,
        )
        stop_checks = Mock(side_effect=[False, True])

        with patch(
            "botcore.commerce.recharge_checks.verify_confirmed_receipt", return_value=None,
        ):
            counts = process_recharge_checks(
                self.block, self.store, should_stop=stop_checks,
            )

        record = self.store.get("recharge_checks", event["id"])
        self.assertEqual(counts, {"credited": 0, "deferred": 0, "failed": 0, "skipped": 0})
        self.assertTrue(record["check_path_error"])
        self.assertNotIn("check_path_inflight", record)
        self.assertNotIn("check_path_token", record)
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_stale_unmatched_receipt_does_not_clear_error_after_configuration_switch(self):
        load_scan_cursor(self.store, 100)
        scan_blocks(self.block, store=self.store)
        event, = self.due()
        retry_recharge_check(
            self.store, event["id"], now=timezone.now(), check_path_error=True,
        )
        stop_checks = Mock(side_effect=[False, True])

        with patch(
            "botcore.commerce.recharge_checks.verify_confirmed_receipt",
            side_effect=UnmatchedReceipt("旧配置不匹配"),
        ):
            counts = process_recharge_checks(
                self.block, self.store, should_stop=stop_checks,
            )

        record = self.store.get("recharge_checks", event["id"])
        self.assertEqual(counts, {"credited": 0, "deferred": 0, "failed": 0, "skipped": 0})
        self.assertTrue(record["check_path_error"])
        self.assertNotIn("check_path_inflight", record)
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_normal_lookup_in_flight_does_not_block_readiness(self):
        load_scan_cursor(self.store, 100)
        scan_blocks(self.block, store=self.store)
        event, = self.due()
        started = Event()
        release = Event()

        def lookup(*args, **kwargs):
            started.set()
            self.assertTrue(release.wait(timeout=2))
            return None

        with patch("botcore.commerce.recharge_checks.verify_confirmed_receipt", side_effect=lookup):
            thread = Thread(target=process_recharge_checks, args=(self.block, self.store))
            thread.start()
            self.assertTrue(started.wait(timeout=2))
            self.assertFalse(has_unresolved_recharge_check_errors(self.store))
            release.set()
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
        self.assertFalse(has_unresolved_recharge_check_errors(self.store))

    def test_expired_in_flight_lookup_blocks_readiness(self):
        now = timezone.now()
        self.store.atomic(lambda txn: txn.put("recharge_checks", 1, {
            "id": 1, "attempts": 0, "next_attempt_at": now.isoformat(),
        }))
        begin_recharge_check(self.store, 1, started_at=now - timedelta(seconds=31))
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_retry_does_not_reset_expired_inflight_lookup_timeout(self):
        now = timezone.now()
        self.store.atomic(lambda txn: txn.put("recharge_checks", 1, {
            "id": 1, "attempts": 0, "next_attempt_at": now.isoformat(),
        }))
        expired_started = now - timedelta(seconds=31)
        first = begin_recharge_check(self.store, 1, started_at=expired_started)
        second = begin_recharge_check(self.store, 1, started_at=now)

        check = self.store.get("recharge_checks", 1)
        self.assertNotEqual(first, second)
        self.assertEqual(check["check_path_started_at"], now.isoformat())
        self.assertEqual(check["check_path_token"], second)
        self.assertFalse(has_unresolved_recharge_check_errors(self.store))

    def test_active_recharge_claim_is_not_duplicated(self):
        now = timezone.now()
        self.store.atomic(lambda txn: txn.put("recharge_checks", 1, {
            "id": 1, "attempts": 0, "next_attempt_at": now.isoformat(),
        }))

        first = begin_recharge_check(self.store, 1, started_at=now)
        second = begin_recharge_check(self.store, 1, started_at=now + timedelta(seconds=1))

        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(self.store.get("recharge_checks", 1)["check_path_token"], first)

    def test_stale_owner_cannot_clear_new_owner_failure(self):
        now = timezone.now()
        self.store.atomic(lambda txn: txn.put("recharge_checks", 1, {
            "id": 1, "attempts": 0, "next_attempt_at": now.isoformat(),
        }))

        first = begin_recharge_check(self.store, 1, started_at=now - timedelta(seconds=31))
        second = begin_recharge_check(self.store, 1, started_at=now)
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertNotEqual(first, second)

        set_recharge_check_error(self.store, 1, True, second)
        clear_recharge_check_error(self.store, 1, first)
        finish_recharge_check(self.store, 1, first)

        current = self.store.get("recharge_checks", 1)
        self.assertTrue(current["check_path_error"])
        self.assertNotIn("check_path_token", current)
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_stale_due_snapshot_cannot_bypass_a_new_retry_delay(self):
        load_scan_cursor(self.store, 100)
        scan_blocks(self.block, store=self.store)
        snapshot = self.due()
        identifier = snapshot[0]["id"]
        token = begin_recharge_check(self.store, identifier)
        retry_recharge_check(self.store, identifier, now=timezone.now(), token=token, check_path_error=True)
        delayed = self.store.get("recharge_checks", identifier)
        with (
            patch("botcore.commerce.recharge_checks.due_recharge_checks", return_value=snapshot),
            patch("botcore.commerce.recharge_checks.verify_confirmed_receipt") as lookup,
        ):
            counts = process_recharge_checks(self.block, self.store)
        lookup.assert_not_called()
        self.assertEqual(counts["skipped"], 1)
        self.assertEqual(self.store.get("recharge_checks", identifier), delayed)

    def test_stale_receipt_cannot_start_credit_after_takeover(self):
        load_scan_cursor(self.store, 100)
        scan_blocks(self.block, store=self.store)
        now = timezone.now()

        def takeover(*args, **kwargs):
            with patch("django.utils.timezone.now", return_value=now + timedelta(seconds=31)):
                token = begin_recharge_check(self.store, 1)
                self.assertIsNotNone(token)
                set_recharge_check_error(self.store, 1, True, token)
            return object()

        with (
            patch("botcore.commerce.recharge_checks.verify_confirmed_receipt", side_effect=takeover),
            patch("botcore.commerce.recharge_checks.credit_confirmed_recharge") as credit,
        ):
            counts = process_recharge_checks(self.block, self.store)
        credit.assert_not_called()
        self.assertEqual(counts["skipped"], 1)
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_failed_completion_keeps_prior_lookup_error_until_replay(self):
        load_scan_cursor(self.store, 100)
        scan_blocks(self.block, store=self.store)
        set_recharge_check_error(self.store, 1, True)
        with (
            patch("botcore.commerce.recharge_checks.verify_confirmed_receipt", side_effect=UnmatchedReceipt()),
            patch("botcore.commerce.recharge_checks.finish_recharge_check", side_effect=TronRedisUnavailable),
            self.assertRaises(TronRedisUnavailable),
        ):
            process_recharge_checks(self.block, self.store)
        self.assertTrue(has_unresolved_recharge_check_errors(self.store))
        self.assertNotIn("check_path_token", self.store.get("recharge_checks", 1))
        with patch("botcore.commerce.recharge_checks.verify_confirmed_receipt", side_effect=UnmatchedReceipt()):
            process_recharge_checks(self.block, self.store)
        self.assertFalse(has_unresolved_recharge_check_errors(self.store))
        self.assertIsNone(self.store.get("recharge_checks", 1))

    def test_recharge_worker_skips_claimed_task_without_querying_provider(self):
        load_scan_cursor(self.store, 100)
        scan_blocks(self.block, store=self.store)
        event, = self.due()
        self.assertIsNotNone(begin_recharge_check(self.store, event["id"]))

        with patch("botcore.commerce.recharge_checks.verify_confirmed_receipt") as verify:
            counts = process_recharge_checks(self.block, self.store)

        verify.assert_not_called()
        self.assertEqual(counts["skipped"], 1)

    def test_retry_rejects_corrupt_inflight_start_time_instead_of_resetting_it(self):
        now = timezone.now()
        self.store.atomic(lambda txn: txn.put("recharge_checks", 1, {
            "id": 1, "attempts": 0, "next_attempt_at": now.isoformat(),
            "check_path_inflight": True, "check_path_started_at": "invalid-time",
        }))

        with self.assertRaisesMessage(TronRedisUnavailable, "在途时间无效"):
            begin_recharge_check(self.store, 1, started_at=now)

        check = self.store.get("recharge_checks", 1)
        self.assertEqual(check["check_path_started_at"], "invalid-time")

    def test_error_and_inflight_readiness_uses_atomic_store_boundary(self):
        now = timezone.now()
        self.store.atomic(lambda txn: (
            txn.put("recharge_checks", 1, {
                "id": 1, "attempts": 0, "next_attempt_at": now.isoformat(),
            }),
            txn.put("recharge_check_meta", "inflight_checks", {
                "items": [{"id": 1, "started_at": (now - timedelta(seconds=31)).isoformat()}],
            }),
            txn.put("recharge_check_meta", "unresolved_errors", {"ids": [], "blocked": False}),
        ))
        with patch.object(self.store, "get", side_effect=AssertionError("read escaped transaction")):
            self.assertTrue(has_unresolved_recharge_check_errors(self.store))

    def test_readiness_observes_failure_after_inflight_state_changes(self):
        now = timezone.now()
        started = now - timedelta(seconds=10)
        self.store.atomic(lambda txn: (
            txn.put("recharge_checks", 1, {
                "id": 1, "attempts": 0, "check_path_inflight": True,
                "check_path_started_at": started.isoformat(), "next_attempt_at": now.isoformat(),
            }),
            txn.put("recharge_check_meta", "inflight_checks", {
                "items": [{"id": 1, "started_at": started.isoformat()}],
            }),
            txn.put("recharge_check_meta", "unresolved_errors", {"ids": [], "blocked": False}),
        ))
        original_atomic = self.store.atomic
        observations = []

        def transition_then_recheck(callback):
            stale_txn = _MemoryTransaction(deepcopy(self.store._rows), self.store._sequences.copy())
            observations.append(callback(stale_txn))
            # 模拟另一事务将正常在途状态改为明确失败，并原子更新两个索引。
            def mark_failed(txn):
                check = txn.get("recharge_checks", 1)
                check["check_path_error"] = True
                check.pop("check_path_inflight", None)
                check.pop("check_path_started_at", None)
                txn.put("recharge_checks", 1, check)
                txn.put("recharge_check_meta", "unresolved_errors", {"version": 2, "blocked": False})
                txn.put("recharge_check_errors", 1, {"id": 1})
                txn.delete("recharge_check_meta", "inflight_checks")

            original_atomic(mark_failed)
            return original_atomic(callback)

        with patch.object(self.store, "atomic", side_effect=transition_then_recheck):
            self.assertTrue(has_unresolved_recharge_check_errors(self.store))
        self.assertEqual(observations, [False])

    def test_replayed_readiness_rechecks_inflight_timeout_clock(self):
        started = timezone.now().replace(microsecond=0)
        self.store.atomic(lambda txn: (
            txn.put("recharge_check_meta", "unresolved_errors", {"version": 2, "blocked": False}),
            txn.put("recharge_check_meta", "inflight_checks", {
                "items": [{"id": 1, "started_at": started.isoformat()}],
            }),
        ))

        clock = [started + timedelta(seconds=29)]

        original_atomic = self.store.atomic
        stale_results = []

        def replay(callback):
            stale_txn = _MemoryTransaction(deepcopy(self.store._rows), self.store._sequences.copy())
            stale_results.append(callback(stale_txn))
            clock.append(started + timedelta(seconds=31))
            return original_atomic(callback)

        with (
            patch("django.utils.timezone.now", side_effect=lambda: clock.pop(0)),
            patch.object(self.store, "atomic", side_effect=replay),
        ):
            self.assertTrue(has_unresolved_recharge_check_errors(self.store))

        self.assertEqual(stale_results, [False])

    def test_lookup_marker_survives_process_interrupt_before_provider_returns(self):
        load_scan_cursor(self.store, 100)
        scan_blocks(self.block, store=self.store)
        event, = self.due()
        with patch(
            "botcore.commerce.recharge_checks.verify_confirmed_receipt", side_effect=KeyboardInterrupt,
        ), self.assertRaises(KeyboardInterrupt):
            process_recharge_checks(self.block, self.store)
        self.assertTrue(self.store.get("recharge_checks", event["id"])["check_path_error"])

    def test_payment_window_asset_amount_and_explicit_success_all_required(self):
        load_scan_cursor(self.store, 100)
        wrong_amount = {**native_transfer(amount=self.amount - 1), "txID": "c1" * 32}
        wrong_asset = {**usdt_transfer(amount=self.amount), "txID": "c2" * 32}
        failed = {**self.transfer, "txID": "c3" * 32, "ret": [{"contractRet": "REVERT"}]}
        wrong_address = {**native_transfer("41" + "02" * 20, amount=self.amount), "txID": "c4" * 32}
        self.block.block["transactions"].extend([wrong_amount, wrong_asset, failed, wrong_address])
        scan_blocks(self.block, store=self.store)
        for height, when in [(101, self.start - timedelta(milliseconds=1)), (102, self.end)]:
            block = FakeTransferBlockProvider({**self.transfer, "txID": f"{height:064x}"}, when, height=height)
            scan_blocks(block, store=self.store)
        self.assertEqual([row["tx_id"] for row in self.due()], [self.tx_id.upper()])
        self.assertEqual(len(self.store.records("events")), 5)

    def test_missing_event_is_deferred_and_can_resume_after_storage_recovers(self):
        load_scan_cursor(self.store, 100)
        scan_blocks(self.block, store=self.store)
        event, = self.due()
        now = timezone.now()
        self.store.atomic(lambda txn: txn.delete("events", event["id"]))
        with self.assertRaisesMessage(TronRedisUnavailable, "扫块记录异常"):
            self.due(now=now)
        self.assertFalse(self.due(now=now))
        self.store.atomic(lambda txn: txn.put("events", event["id"], event))
        self.assertEqual(self.due(now=now + timedelta(seconds=15)), [event])

    def test_disabled_address_keeps_only_matching_opened_usdt_order(self):
        load_scan_cursor(self.store, 100)
        ShopReceivingAddress.objects.update(enabled=False)
        ShopRechargeRequest.objects.update(currency="USDT")
        self.block.block["transactions"].append({**usdt_transfer(amount=self.amount), "txID": "cd" * 32})
        scan_blocks(self.block, store=self.store)
        self.assertEqual(self.due(), self.store.records("events"))
        self.assertEqual([row["currency"] for row in self.due()], ["USDT"])

    def test_missing_block_time_never_advances_past_an_order_candidate(self):
        load_scan_cursor(self.store, 100)
        del self.block.block["block_header"]
        with self.assertRaisesRegex(ValueError, "区块时间"):
            scan_blocks(self.block, store=self.store)
        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 100)
        self.assertFalse(self.due())

    def block_at_height(self, height):
        when = self.start + timedelta(seconds=3 * (height - 100))
        return FakeTransferBlockProvider(self.transfer, when, height=height).block

    def test_failed_tip_read_keeps_existing_or_newly_selected_start_height(self):
        self.block.height = 200
        for resume in (None, 25):
            with self.subTest(resume=resume):
                self.store = MemoryTronStore()
                if resume is not None:
                    load_scan_cursor(self.store, resume)
                with patch.object(self.block, "get_block", side_effect=TimeoutError("模拟节点超时")) as fetch:
                    with self.assertRaises(TimeoutError):
                        scan_blocks(self.block, store=self.store, single_block=True)
                fetch.assert_called_once_with(200)
                self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], resume or 200)
                self.assertFalse(self.store.records("events"))
                self.assertFalse(self.due())

    def test_open_order_never_forces_a_scan_from_its_opening(self):
        self.start = timezone.now().replace(microsecond=0) - timedelta(minutes=5)
        ShopRechargeRequest.objects.update(
            status=ShopRechargeRequest.Status.PENDING,
            created_at=self.start, expires_at=self.start + timedelta(minutes=30),
        )
        self.block.height = 200
        for resume, expected_height, skipped in [(None, 200, 0), (25, 200, 175), (150, 200, 50), (151, 151, 0)]:
            with self.subTest(resume=resume):
                self.store = MemoryTronStore()
                if resume is not None:
                    load_scan_cursor(self.store, resume)
                with patch.object(self.block, "get_block", side_effect=self.block_at_height) as fetch:
                    result = scan_blocks(self.block, store=self.store, single_block=True)
                fetch.assert_called_once_with(expected_height)
                self.assertEqual(result.get("skipped", 0), skipped)
                self.assertEqual(result["last_scanned_block"], expected_height)
                self.assertEqual([event["block_number"] for event in self.due()], [expected_height])

    def test_skip_keeps_already_queued_checks_and_does_not_replay_missed_payments(self):
        scan_blocks(self.block, store=self.store)
        event, = self.due()
        self.block.height = 800
        with patch.object(self.block, "get_block", side_effect=self.block_at_height) as fetch:
            result = scan_blocks(self.block, store=self.store)
        fetch.assert_called_once_with(800)
        self.assertEqual(result["skipped"], 699)
        self.assertEqual(self.due(), [event])
