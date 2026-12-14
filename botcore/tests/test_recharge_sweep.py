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

    def test_long_resume_only_backlog_and_slow_search_cannot_skip_payment(self):
        self.order()
        main = load_scan_cursor(self.store, 42)
        self.period = 4
        self.opening_height = 400_000
        self.tip = self.opening_height + 3_000
        self.transactions = {self.opening_height: [self.transfer]}
        for _ in range(8):
            self.reads.clear()
            sweep_recharge_blocks(self, self.store)
            self.assertLessEqual(len(self.reads), 8)
            self.assertEqual(len({deadline for _, deadline in self.reads}), 1)
            if self.due():
                break
        event, = self.due()
        self.assertEqual(event["block_number"], self.opening_height)
        self.assertEqual(self.store.get("cursor", "mainnet"), main)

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
        read = self.get_solid_block

        def concurrent_read(number, *, deadline):
            if number is None:
                with patch.object(self, "get_solid_block", side_effect=read):
                    self.assertEqual(sweep_recharge_blocks(self, self.store), 1)
                    event, = self.due()
                    finish_recharge_check(self.store, event["id"])
            return read(number, deadline=deadline)

        with patch.object(self, "get_solid_block", side_effect=concurrent_read):
            self.assertEqual(sweep_recharge_blocks(self, self.store), 0)
        self.assertEqual(self.cursor()["next_block"], 101)
        self.assertFalse(self.due())
        self.assertEqual(len(self.store.records("recharge_by_transfer")), 1)

    def test_bad_solid_cursor_or_block_fails_closed(self):
        self.order()
        with patch.object(self, "get_solid_block", return_value={"block_header": {"raw_data": {"number": 100}}}):
            with self.assertRaisesRegex(ValueError, "时间"):
                sweep_recharge_blocks(self, self.store)
        self.assertIsNone(self.cursor())
        invalid = {"next_block": 101, "block_timestamp": None}
        self.store.atomic(lambda txn: txn.put("cursor", "shop_solid", invalid))
        with self.assertRaisesMessage(TronRedisUnavailable, "游标无效"):
            sweep_recharge_blocks(self, self.store)
        self.assertEqual(self.cursor(), invalid)
        self.assertFalse(self.due())
