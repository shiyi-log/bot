"""固化窗口补扫只会生成充值候选，主扫块仍可正常发送订阅提醒。"""

from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from botcore.commerce.chain_receipts import due_recharge_checks, finish_recharge_check
from botcore.commerce.models import ShopAccount
from botcore.commerce.recharges import ShopRechargeRequest
from botcore.models import TelegramBot, TelegramUser, TronAddress, TronSubscription
from botcore.tests.test_tron_notification_events import (
    RECIPIENT_HEX, FakeTransferBlockProvider, native_transfer, usdt_transfer,
)
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address
from botcore.tron.recharge_sweep import sweep_recharge_blocks
from botcore.tron.redis_store import TronRedisUnavailable
from botcore.tron.scan_cursor import load_scan_cursor
from botcore.tron.scanner import scan_blocks


class RechargeSweepTests(TestCase):
    amount = 1_250_100
    tx_id = "ab" * 32

    def setUp(self):
        self.store = MemoryTronStore()
        self.start = timezone.now().replace(microsecond=0) - timedelta(hours=1)
        self.bot = TelegramBot.objects.create(name="固化补扫", telegram_id=101, enabled=True)
        self.user = TelegramUser.objects.create(telegram_id=201)
        self.account = ShopAccount.objects.create(bot=self.bot, telegram_bot_id=101, user=self.user)
        self.address = hex_to_address(RECIPIENT_HEX)
        self.opening_height = self.tip = 100
        self.period = 3
        self.reads = []
        self.transfer = {**native_transfer(amount=self.amount), "txID": self.tx_id}
        self.transactions = {100: [self.transfer]}

    def order(self, currency="TRX"):
        with patch("django.utils.timezone.now", return_value=self.start):
            return ShopRechargeRequest.objects.create(
                account=self.account, receiving_address=self.address, currency=currency, requested_amount_sun=1_250_000,
                expected_amount_sun=self.amount, expires_at=self.start + timedelta(minutes=30),
                status=ShopRechargeRequest.Status.EXPIRED,
            )

    def get_solid_block(self, number, *, deadline):
        self.reads.append((number, deadline))
        height = self.tip if number is None else number
        stamp = self.start + timedelta(seconds=self.period * (height - self.opening_height))
        return {
            "block_header": {"raw_data": {"number": height, "timestamp": int(stamp.timestamp() * 1000)}},
            "transactions": self.transactions.get(height, []),
        }

    def due(self):
        return due_recharge_checks(self.store, now=timezone.now(), limit=5)

    def cursor(self):
        return self.store.get("cursor", "shop_solid")

    def test_no_poll_without_uncovered_orders_or_after_stop(self):
        self.assertEqual(sweep_recharge_blocks(self, self.store), 0)
        self.order()
        self.assertEqual(sweep_recharge_blocks(self, self.store, should_stop=lambda: True), 0)
        self.assertFalse(self.reads)
        self.tip = 99
        self.assertEqual(sweep_recharge_blocks(self, self.store), 0)
        self.assertFalse(self.due())
        self.assertEqual(len(self.reads), 1)

    def test_reorg_adds_payment_only_to_solid_chain_without_touching_main_history(self):
        self.order("USDT")
        self.transactions[100] = [{**usdt_transfer(amount=self.amount), "txID": self.tx_id}]
        main = load_scan_cursor(self.store, 100)
        ordinary = FakeTransferBlockProvider(self.transfer, self.start)
        ordinary.block["transactions"] = []
        scan_blocks(ordinary, store=self.store)
        self.assertFalse(self.due())
        self.assertEqual(sweep_recharge_blocks(self, self.store), 1)
        event, = self.due()
        self.assertEqual((event["currency"], event["amount_sun"]), ("USDT", self.amount))
        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], main["next_block"] + 1)
        self.assertEqual(self.cursor()["next_block"], 101)
        for collection in ("events", "event_index", "events_by_tx", "notifications", "alerts"):
            self.assertFalse(self.store.records(collection))
        self.assertEqual(sweep_recharge_blocks(self, self.store), 0)

    def test_both_scan_orders_share_one_task_and_allow_regular_notices(self):
        self.order()
        subscription = TronSubscription.objects.create(
            bot=self.bot, telegram_bot_id=101, user=self.user,
            address=TronAddress.objects.create(address=self.address, admin_managed=False),
            transfer_started_at=self.start - timedelta(seconds=1), trx_threshold_sun=1,
        )
        block = FakeTransferBlockProvider({**self.transfer, "txID": self.tx_id.upper()}, self.start)
        for solid_first in (False, True):
            with self.subTest(solid_first=solid_first):
                self.store = MemoryTronStore()
                load_scan_cursor(self.store, 100)
                self.store.atomic(lambda txn: txn.reserve_id("events", 10))
                if solid_first:
                    sweep_recharge_blocks(self, self.store)
                    self.assertFalse(self.store.records("events"))
                result = scan_blocks(block, store=self.store)
                self.assertEqual(result["notifications"], 1)
                if not solid_first:
                    sweep_recharge_blocks(self, self.store)
                notice, = self.store.records("notifications")
                self.assertEqual((notice["source_id"], notice["subscription_id"]), (11, subscription.pk))
                check, = self.due()
                self.assertEqual(check["id"], 1)
                finish_recharge_check(self.store, check["id"])
                self.assertFalse(self.due())
                self.assertEqual(self.store.get("recharge_by_transfer", f"{self.tx_id}:0"), {"id": 1})
                self.assertEqual(self.store.get("events_by_tx", self.tx_id), {"event_ids": [11]})

    def test_failed_commit_keeps_solid_payment_pending_and_can_resume(self):
        self.order()
        commit = self.store._commit

        def fail_payment(txn):
            if txn.get("recharge_checks", 1):
                raise RuntimeError("模拟 Redis 故障")
            commit(txn)

        with patch.object(self.store, "_commit", side_effect=fail_payment):
            with self.assertRaisesRegex(RuntimeError, "模拟 Redis 故障"):
                sweep_recharge_blocks(self, self.store)
        self.assertLessEqual((self.cursor() or {}).get("next_block", 1), 100)
        self.assertFalse(self.store.records("recharge_by_transfer"))
        self.assertFalse(self.due())
        self.assertEqual(sweep_recharge_blocks(self, self.store), 1)
        self.assertEqual(len(self.due()), 1)

    def test_expired_window_does_not_replay_deep_history_or_old_seek(self):
        self.order()
        main = load_scan_cursor(self.store, 42)
        self.period = 4
        self.opening_height = 400_000
        self.tip = self.opening_height + 3_000
        self.transactions = {self.opening_height: [self.transfer]}
        self.store.atomic(lambda txn: txn.put("cursor", "shop_solid", {
            "next_block": 1, "block_timestamp": None,
            "seek": {"opening": self.start.isoformat(), "low": 399_990, "high": 400_010},
        }))
        with self.assertLogs("botcore.tron.recharge_sweep", level="WARNING"):
            self.assertEqual(sweep_recharge_blocks(self, self.store), 1)
        self.assertEqual([height for height, _ in self.reads], [None, self.tip - 50])
        self.assertEqual(self.cursor()["next_block"], self.tip + 1)
        self.assertNotIn("seek", self.cursor())
        self.assertFalse(self.due())
        self.reads.clear()
        self.assertEqual(sweep_recharge_blocks(self, self.store), 0)
        self.assertFalse(self.reads)
        self.assertEqual(self.store.get("cursor", "mainnet"), main)

    def test_main_jump_invalidates_inflight_solid_seek_and_waits_for_target(self):
        self.order()
        load_scan_cursor(self.store, 10)
        self.store.atomic(lambda txn: txn.put("cursor", "shop_solid", {
            "next_block": 1, "block_timestamp": None,
            "seek": {"opening": self.start.isoformat(), "low": 100, "high": 100},
        }))
        ordinary = FakeTransferBlockProvider(self.transfer, self.start, height=120)
        ordinary.block["transactions"] = []
        read = self.get_solid_block

        def jump_during_read(number, *, deadline):
            if number is None:
                self.assertEqual(scan_blocks(ordinary, store=self.store)["skipped"], 110)
            return read(number, deadline=deadline)

        with patch.object(self, "get_solid_block", side_effect=jump_during_read):
            self.assertEqual(sweep_recharge_blocks(self, self.store), 0)
        floor = {"next_block": 120, "block_timestamp": None, "skipped_to": 120}
        self.assertEqual(self.cursor(), floor)
        self.tip = 119
        self.reads.clear()
        self.assertEqual(sweep_recharge_blocks(self, self.store), 0)
        self.assertEqual([height for height, _ in self.reads], [None])
        self.assertFalse(self.due())
        self.assertEqual(self.cursor(), floor)
        self.tip = 120
        self.transactions[120] = [{**self.transfer, "txID": "cd" * 32}]
        self.assertEqual(sweep_recharge_blocks(self, self.store), 1)
        self.assertEqual(self.due()[0]["block_number"], 120)
        self.assertEqual(self.cursor()["next_block"], 121)
        self.assertNotIn("skipped_to", self.cursor())

    def test_main_jump_never_rewinds_a_newer_solid_cursor(self):
        load_scan_cursor(self.store, 10)
        newer = {"next_block": 126, "block_timestamp": self.start.isoformat()}
        self.store.atomic(lambda txn: txn.put("cursor", "shop_solid", newer))
        ordinary = FakeTransferBlockProvider(self.transfer, self.start, height=120)

        self.assertEqual(scan_blocks(ordinary, store=self.store)["skipped"], 110)
        self.assertEqual(self.cursor(), newer)

    def test_main_jump_floor_survives_interrupted_window_lookup(self):
        self.order()
        self.tip = 105
        self.store.atomic(lambda txn: txn.put("cursor", "shop_solid", {
            "next_block": 90, "block_timestamp": None, "skipped_to": 90,
        }))
        with patch("botcore.tron.recharge_sweep._MAX_READS", 2):
            self.assertEqual(sweep_recharge_blocks(self, self.store), 0)
        self.assertIn("seek", self.cursor())
        self.assertEqual(self.cursor()["skipped_to"], 90)
        self.assertGreater(sweep_recharge_blocks(self, self.store), 0)
        self.assertTrue(all(height is None or height >= 90 for height, _ in self.reads))
        self.assertEqual(self.due()[0]["block_number"], 100)
        self.assertNotIn("skipped_to", self.cursor())

    def test_continuous_window_preserves_fifty_and_skips_fifty_one_atomically(self):
        self.order()
        self.transactions = {101: [self.transfer]}
        self.assertEqual(sweep_recharge_blocks(self, self.store), 1)
        self.tip = 150
        self.reads.clear()
        with self.assertNoLogs("botcore.tron.recharge_sweep", level="WARNING"):
            self.assertGreater(sweep_recharge_blocks(self, self.store), 0)
        self.assertEqual(self.reads[1][0], 101)
        self.assertEqual(self.due()[0]["block_number"], 101)

        old = self.cursor()
        first = old["next_block"]
        self.tip = first + 50
        self.transactions[first] = [{**self.transfer, "txID": "ef" * 32}]
        self.transactions[self.tip] = [{**self.transfer, "txID": "cd" * 32}]
        with (
            patch.object(self.store, "_commit", side_effect=RuntimeError("临时写入失败")),
            self.assertNoLogs("botcore.tron.recharge_sweep", level="WARNING"),
            self.assertRaisesRegex(RuntimeError, "临时写入失败"),
        ):
            sweep_recharge_blocks(self, self.store)
        self.assertEqual(self.cursor(), old)
        self.assertEqual(len(self.due()), 1)
        self.reads.clear()
        with self.assertLogs("botcore.tron.recharge_sweep", level="WARNING") as logs:
            self.assertEqual(sweep_recharge_blocks(self, self.store), 1)
        self.assertEqual([height for height, _ in self.reads], [None])
        self.assertIn(f"first_skipped_block={first} last_skipped_block={self.tip - 1}", logs.output[0])
        self.assertEqual(self.cursor()["next_block"], self.tip + 1)
        self.assertEqual([event["block_number"] for event in self.due()], [101, self.tip])

    def test_first_window_and_idle_gap_measure_backlog_from_opening(self):
        self.order()
        self.opening_height = 400_000
        self.period = 4
        for gap in (False, True):
            for pending in (1, 50, 51):
                with self.subTest(gap=gap, pending=pending):
                    self.store = MemoryTronStore()
                    self.reads.clear()
                    if gap:
                        self.store.atomic(lambda txn: txn.put("cursor", "shop_solid", {
                            "next_block": 50, "block_timestamp": (self.start - timedelta(days=20)).isoformat(),
                        }))
                    self.tip = self.opening_height + pending - 1
                    self.transactions = {self.opening_height: [self.transfer]}
                    if pending > 50:
                        self.transactions[self.tip] = [{**self.transfer, "txID": "cd" * 32}]
                    for _ in range(2):
                        self.reads.clear()
                        sweep_recharge_blocks(self, self.store)
                        self.assertLessEqual(len(self.reads), 8)
                        self.assertEqual(len({deadline for _, deadline in self.reads}), 1)
                        self.assertTrue(all(height is None or height >= self.tip - 50 for height, _ in self.reads))
                        if self.due():
                            break
                    event, = self.due()
                    self.assertEqual(event["block_number"], self.tip if pending > 50 else self.opening_height)

    def test_invalid_boundary_time_cannot_skip_recent_payment(self):
        self.order()
        self.period = 0
        with self.assertRaisesRegex(ValueError, "时间顺序"):
            sweep_recharge_blocks(self, self.store)
        self.assertIsNone(self.cursor())
        self.assertFalse(self.due())
        self.period = 3
        self.assertEqual(sweep_recharge_blocks(self, self.store), 1)
        self.assertEqual(self.due()[0]["block_number"], self.tip)

    def test_window_closure_excludes_late_transfer_and_ends_polling(self):
        self.order()
        self.tip = 701
        self.transactions = {700: [self.transfer]}
        self.store.atomic(lambda txn: txn.put("cursor", "shop_solid", {
            "next_block": 699, "block_timestamp": (self.start + timedelta(seconds=1794)).isoformat(),
        }))
        self.assertEqual(sweep_recharge_blocks(self, self.store), 2)
        self.assertEqual(self.cursor()["next_block"], 701)
        self.assertFalse(self.due())
        self.reads.clear()
        self.assertEqual(sweep_recharge_blocks(self, self.store), 0)
        self.assertFalse(self.reads)

    def test_competing_sweep_cannot_overwrite_newer_cursor_or_reopen_completed_check(self):
        self.order()
        self.tip = 150
        self.transactions[self.tip] = [{**self.transfer, "txID": "cd" * 32}]
        read = self.get_solid_block

        def concurrent_read(number, *, deadline):
            if number is None:
                with patch.object(self, "get_solid_block", side_effect=read):
                    self.assertEqual(sweep_recharge_blocks(self, self.store), 1)
                    event, = self.due()
                    finish_recharge_check(self.store, event["id"])
            return read(number, deadline=deadline)

        with (
            patch.object(self, "get_solid_block", side_effect=concurrent_read),
            self.assertLogs("botcore.tron.recharge_sweep", level="WARNING") as logs,
        ):
            self.assertEqual(sweep_recharge_blocks(self, self.store), 0)
        self.assertEqual(len(logs.output), 1)
        self.assertEqual(self.cursor()["next_block"], 151)
        self.assertFalse(self.due())
        self.assertEqual(len(self.store.records("recharge_by_transfer")), 1)

    def test_bad_solid_cursor_or_block_fails_closed(self):
        self.order()
        with patch.object(self, "get_solid_block", return_value={"block_header": {"raw_data": {"number": 100}}}):
            with self.assertRaisesRegex(ValueError, "时间"):
                sweep_recharge_blocks(self, self.store)
        self.assertIsNone(self.cursor())
        for marker in ({}, {"skipped_to": 100}, {"skipped_to": 101.0}):
            invalid = {"next_block": 101, "block_timestamp": None, **marker}
            self.store.atomic(lambda txn: txn.put("cursor", "shop_solid", invalid))
            with self.assertRaisesMessage(TronRedisUnavailable, "游标无效"):
                sweep_recharge_blocks(self, self.store)
            self.assertEqual(self.cursor(), invalid)
        self.assertFalse(self.due())
