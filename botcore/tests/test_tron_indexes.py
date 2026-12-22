from copy import deepcopy
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from botcore.commerce.models import ShopLedgerEntry
from botcore.commerce.recharges import (
    RechargeError, ShopReceivingAddress, confirm_recharge, recharge_receipt_options, submit_recharge,
)
from botcore.commerce.services import ShopOwner
from botcore.models import TelegramBot, TelegramUser, TronAddress, TronAlert, TronSubscription, TronTransferEvent
from botcore.tests.test_tron_block_transfers import OWNER, RECIPIENT, call, native, transaction, trigger
from botcore.tests.test_tron_notification_events import FakeTransferBlockProvider
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address
from botcore.tron.redis_import import import_legacy_tron_records
from botcore.tron.redis_store import TronRedisUnavailable
from botcore.tron.scanner import scan_blocks


TX = "aBcD" * 16
COMMAND = "botcore.management.commands.repair_tron_indexes"


@override_settings(TRON_REDIS_URL="redis://example.test/0")
class TronIndexTests(TestCase):
    def setUp(self):
        self.store = MemoryTronStore()
        self.bot = TelegramBot.objects.create(name="测试", telegram_id=101)
        self.user = TelegramUser.objects.create(telegram_id=202)
        self.address = TronAddress.objects.create(address=hex_to_address(OWNER))
        self.event = {
            "currency": "TRX", "contract_address": "", "from_address": self.address.address,
            "to_address": hex_to_address(RECIPIENT), "amount_sun": 10, "block_number": 100,
            "tx_id": TX, "event_index": 0,
        }
        self.alert = {
            "address": self.address.pk, "alert_type": "permission_changed", "tx_id": TX, "event_index": 2,
        }
        ShopReceivingAddress.objects.create(
            bot=self.bot, telegram_bot_id=101, address=self.event["to_address"],
        )
        self.owner = ShopOwner(self.bot.pk, 101, 202)
        self.admin = get_user_model().objects.create_superuser(username="reviewer")

    def repair(self, *, apply=False):
        output = StringIO()
        with patch(f"{COMMAND}.get_tron_store", return_value=self.store):
            call_command("repair_tron_indexes", *(["--apply"] if apply else []), stdout=output)
        return output.getvalue()

    def replay(self, tx_id):
        self.store.atomic(lambda txn: txn.put("cursor", "mainnet", {"next_block": 100, "last_scanned_block": 99}))
        block = FakeTransferBlockProvider(transaction(
            native(10), native(20), trigger(call("095ea7b3", 2)), tx_id=tx_id,
        ), timezone.now())
        return scan_blocks(block, store=self.store)

    def test_case_replays_keep_raw_hash_and_contract_offsets_without_duplicate_notices(self):
        TronSubscription.objects.create(
            bot=self.bot, telegram_bot_id=101, address=self.address, user=self.user,
            transfer_started_at=timezone.now() - timedelta(minutes=1), trx_threshold_sun=1,
        )
        first = self.replay(TX)
        self.assertEqual((first["notifications"], first["alerts"]), (1, 1))
        for value in (TX.upper(), TX.lower(), TX.swapcase()):
            replay = self.replay(value)
            self.assertEqual((replay["notifications"], replay["alerts"]), (0, 0))
        self.assertEqual([(row["tx_id"], row["event_index"]) for row in self.store.records("events")], [
            (TX, 0), (TX, 1),
        ])
        self.assertEqual(self.store.get("events_by_tx", TX.lower()), {"event_ids": [1, 2]})
        self.assertEqual(self.store.get("event_index", f"{TX.lower()}:1"), {"id": 2})
        alert_key = f"{self.address.pk}:authorization_changed:{TX.lower()}:2"
        self.assertEqual(self.store.get("alert_index", alert_key), {"id": 1})
        self.assertEqual(self.store.get("alerts", 1)["tx_id"], TX)
        notice, = self.store.records("notifications")
        self.assertEqual(notice["asset_event_ids"], [1, 2])
        for event_id in notice["asset_event_ids"]:
            key = f"{notice['subscription_id']}:transfer:{event_id}"
            self.assertEqual(self.store.get("notification_index", key), {"id": notice["id"]})
        daily, = self.store.records("transfer_daily")
        self.assertEqual(daily["totals"]["expense_sun"], 30)

    def test_non_hash_ids_remain_case_sensitive(self):
        self.replay("legacy")
        self.replay("LEGACY")
        self.assertEqual(len(self.store.records("events")), 4)
        self.assertEqual(len(self.store.records("alerts")), 2)
        self.assertEqual(self.store.records("events_by_tx"), [])

    def test_legacy_mixed_case_and_uppercase_are_not_replayed(self):
        def seed(txn):
            txn.reserve_id("events", 2)
            txn.put("events", 1, {**self.event, "id": 1})
            txn.put("event_index", f"{TX}:0", {"id": 1})
            txn.put("events_by_tx", TX.lower(), {"event_ids": [1]})
            txn.put("events", 2, {**self.event, "tx_id": TX.upper(), "event_index": 1, "id": 2})
            txn.put("event_index", f"{TX.upper()}:1", {"id": 2})
            txn.put("alerts", 5, {
                "id": 5, "address": self.address.pk, "alert_type": "authorization_changed",
                "tx_id": TX.upper(), "event_index": 2,
            })
            txn.put("alert_index", f"{self.address.pk}:authorization_changed:{TX.upper()}:2", {"id": 5})

        self.store.atomic(seed)
        self.replay(TX.lower())
        self.assertEqual(len(self.store.records("events")), 2)
        self.assertEqual(len(self.store.records("alerts")), 1)

    def test_import_normalizes_chain_indexes_across_address_and_alert_type(self):
        event = TronTransferEvent.objects.create(**self.event)
        other = TronAddress.objects.create(address=hex_to_address(RECIPIENT))
        alerts = [
            TronAlert.objects.create(address=address, alert_type=kind, tx_id=TX, event_index=1)
            for address in [self.address, other] for kind in ["permission_changed", "authorization_changed"]
        ]
        store = MemoryTronStore(initialized=False)
        import_legacy_tron_records(store)
        self.assertEqual(store.get("event_index", f"{TX.lower()}:0"), {"id": event.pk})
        self.assertEqual(store.get("events", event.pk)["tx_id"], TX)
        for alert in alerts:
            key = f"{alert.address_id}:{alert.alert_type}:{TX.lower()}:1"
            self.assertEqual(store.get("alert_index", key), {"id": alert.pk})
            self.assertEqual(store.get("alerts", alert.pk)["tx_id"], TX)

    def test_import_keeps_each_duplicate_source_but_never_credits_a_conflicting_hash(self):
        pending = submit_recharge(self.owner, tx_id=TX)
        ids = [
            TronTransferEvent.objects.create(**{**self.event, "tx_id": raw}).pk
            for raw in (TX, TX.upper())
        ]
        self.store = MemoryTronStore(initialized=False)
        import_legacy_tron_records(self.store)
        self.assertCountEqual(self.store.get("events_by_tx", TX.lower())["event_ids"], ids)
        self.assertCountEqual([row["tx_id"] for row in self.store.records("events")], [TX, TX.upper()])
        self.assertIn("来源冲突", self.repair())
        with (
            patch("botcore.commerce.recharges.get_tron_store", return_value=self.store),
            self.assertRaisesRegex(RechargeError, "唯一"),
        ):
            confirm_recharge(pending.pk, event_index=0, reviewed_by=self.admin, verified=True)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_preview_then_apply_only_adds_missing_indexes_and_reports_unobserved_claims(self):
        pending = submit_recharge(self.owner, tx_id=TX)
        missing = submit_recharge(self.owner, tx_id="bb" * 32)
        wrong_recipient = submit_recharge(self.owner, tx_id="cc" * 32)

        def seed(txn):
            txn.put("events", 3, {**self.event, "id": 3})
            txn.put("events", 8, {**self.event, "id": 8, "event_index": 1})
            txn.put("events", 9, {**self.event, "id": 9, "tx_id": "cc" * 32, "to_address": "other"})
            txn.put("alerts", 14, {**self.alert, "id": 14})
            txn.put("alerts", 15, {"id": 15, "alert_type": "resource_changed", "tx_id": ""})
            txn.put("event_index", f"{TX}:0", {"id": 3})
            txn.put("events_by_tx", TX.lower(), {"event_ids": [8]})
            txn.put("notifications", 99, {"status": "pending", "lease_id": "synthetic-lease"})
            txn.put("cursor", "mainnet", {"next_block": 101, "last_scanned_block": 100})

        self.store.atomic(seed)
        before = deepcopy(self.store._rows)
        preview = self.repair()
        self.assertIn("预览", preview)
        self.assertIn(f"申请 #{missing.pk} 缺少", preview)
        self.assertIn(f"申请 #{wrong_recipient.pk} 缺少", preview)
        self.assertNotIn(f"申请 #{pending.pk} 缺少", preview)
        self.assertNotIn(self.event["to_address"], preview)
        self.assertNotIn(TX.lower(), preview.lower())
        self.assertEqual(self.store._rows, before)
        self.repair(apply=True)
        for key in ("meta", "events", "alerts", "notifications", "cursor"):
            self.assertEqual(self.store._rows[key], before[key])
        self.assertEqual(self.store._sequences, {})
        self.assertEqual(self.store.get("events_by_tx", TX.lower()), {"event_ids": [8, 3]})
        self.assertEqual(self.store.get("event_index", f"{TX}:0"), {"id": 3})
        self.assertEqual(self.store.get("event_index", f"{TX.lower()}:0"), {"id": 3})
        alert_key = f"{self.address.pk}:permission_changed:{TX.lower()}:2"
        self.assertEqual(self.store.get("alert_index", alert_key), {"id": 14})
        self.assertEqual(len(self.store.records("alert_index")), 1)
        after = deepcopy(self.store._rows)
        self.assertIn("已补 0", self.repair(apply=True))
        self.assertEqual(self.store._rows, after)
        with patch("botcore.commerce.recharges.get_tron_store", return_value=self.store):
            options, legacy = recharge_receipt_options(pending)
        self.assertFalse(legacy)
        self.assertEqual([receipt.event_index for receipt in options], [0, 1])
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_conflicting_sources_never_choose_one_or_credit_a_claim(self):
        pending = submit_recharge(self.owner, tx_id=TX)

        def seed(txn):
            for identifier, raw in [(3, TX), (4, TX.swapcase())]:
                txn.put("events", identifier, {**self.event, "id": identifier, "tx_id": raw})
                txn.put("event_index", f"{raw}:0", {"id": identifier})
                txn.put("alerts", identifier, {**self.alert, "id": identifier, "tx_id": raw})
            txn.put("events_by_tx", TX.lower(), {"event_ids": [3]})

        self.store.atomic(seed)
        output = self.repair(apply=True)
        self.assertIn("冲突", output)
        self.assertIn("3,4", output)
        self.assertNotIn(TX.lower(), output.lower())
        self.assertIsNone(self.store.get("event_index", f"{TX.lower()}:0"))
        self.assertFalse(self.store.records("alert_index"))
        self.assertEqual(self.store.get("events_by_tx", TX.lower()), {"event_ids": [3, 4]})
        with (
            patch("botcore.commerce.recharges.get_tron_store", return_value=self.store),
            self.assertRaisesRegex(RechargeError, "唯一"),
        ):
            confirm_recharge(pending.pk, event_index=0, reviewed_by=self.admin, verified=True)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_malformed_receipt_skips_whole_transaction_with_or_without_pending_request(self):
        def seed(txn):
            txn.put("events", 3, {**self.event, "id": 3})
            invalid = {**self.event, "id": 4, "tx_id": TX.upper(), "event_index": 1}
            del invalid["amount_sun"]
            txn.put("events", 4, invalid)
            txn.put("events_by_tx", TX.lower(), {"event_ids": [3]})

        self.store.atomic(seed)
        before = deepcopy(self.store._rows)
        for has_pending in (False, True):
            pending = submit_recharge(self.owner, tx_id=TX) if has_pending else None
            for apply in (False, True):
                with self.subTest(has_pending=has_pending, apply=apply):
                    output = self.repair(apply=apply)
                    self.assertIn("事件 #4 的凭证格式无效", output)
                    self.assertIn("跳过整笔交易", output)
                    self.assertIn("补 0 个索引字段", output)
                    self.assertNotIn(TX.lower(), output.lower())
                    self.assertEqual(self.store._rows, before)
                    if pending:
                        self.assertNotIn(f"申请 #{pending.pk} 缺少", output)
                        with patch("botcore.commerce.recharges.get_tron_store", return_value=self.store):
                            receipts, legacy = recharge_receipt_options(pending)
                        self.assertFalse(legacy)
                        self.assertEqual([receipt.event_index for receipt in receipts], [0])

    def test_bad_identity_cannot_make_another_source_appear_unique(self):
        def seed(txn):
            txn.put("events", 4, {**self.event, "id": 9})
            txn.put("events", 3, {**self.event, "id": 3})
            txn.put("events", 5, {**self.event, "id": 5, "tx_id": "ef" * 32})

        self.store.atomic(seed)
        self.assertIn("跳过整笔交易", self.repair(apply=True))
        self.assertIsNone(self.store.get("event_index", f"{TX.lower()}:0"))
        self.assertIsNone(self.store.get("events_by_tx", TX.lower()))
        self.assertEqual(self.store.get("events_by_tx", "ef" * 32), {"event_ids": [5]})
        self.assertIn("已补 0", self.repair(apply=True))

    def test_retry_revalidates_receipt_before_adding_any_index_for_transaction(self):
        self.store.atomic(lambda txn: txn.put("events", 1, {**self.event, "id": 1}))
        original = self.store.atomic

        def replay(callback):
            def retry(txn):
                with self.assertNumQueries(0):
                    callback(deepcopy(txn))
                    txn.put("events", 1, {**self.event, "id": 1, "amount_sun": None})
                    return callback(txn)
            return original(retry)

        with patch.object(self.store, "atomic", side_effect=replay):
            output = self.repair(apply=True)
        self.assertIn("事件 #1 的凭证格式无效", output)
        self.assertIn("已补 0", output)
        self.assertFalse(self.store.records("event_index"))
        self.assertFalse(self.store.records("events_by_tx"))

    def test_mismatched_alert_id_blocks_only_the_same_alert_key(self):
        def seed(txn):
            txn.put("alerts", 3, {**self.alert, "id": 3})
            txn.put("alerts", 4, {**self.alert, "id": 9, "tx_id": TX.upper()})
            txn.put("alerts", 5, {**self.alert, "id": 5, "event_index": 3})

        self.store.atomic(seed)
        before = deepcopy(self.store._rows)
        preview = self.repair()
        self.assertEqual(self.store._rows, before)
        self.assertIn("alert_index 1", preview)
        self.assertIn("跳过同键告警", self.repair(apply=True))
        key = f"{self.address.pk}:permission_changed:{TX.lower()}"
        self.assertIsNone(self.store.get("alert_index", f"{key}:2"))
        self.assertEqual(self.store.get("alert_index", f"{key}:3"), {"id": 5})
        self.assertEqual(self.store._rows["alerts"], before["alerts"])
        self.assertIn("已补 0", self.repair(apply=True))

    def test_existing_conflicting_pointer_is_never_replaced_or_used_to_approve(self):
        pending = submit_recharge(self.owner, tx_id=TX)

        def seed(txn):
            txn.put("events", 3, {**self.event, "id": 3})
            txn.put("events_by_tx", TX.lower(), {"event_ids": [3]})
            txn.put("event_index", f"{TX.lower()}:0", {"id": 42})

        self.store.atomic(seed)
        self.assertIn("冲突", self.repair(apply=True))
        self.assertEqual(self.store.get("event_index", f"{TX.lower()}:0"), {"id": 42})
        with (
            patch("botcore.commerce.recharges.get_tron_store", return_value=self.store),
            self.assertRaises(RechargeError),
        ):
            confirm_recharge(pending.pk, event_index=0, reviewed_by=self.admin, verified=True)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_scanner_rejects_dangling_event_pointer_before_advancing_cursor(self):
        self.store.atomic(lambda txn: txn.put("event_index", f"{TX.lower()}:0", {"id": 42}))

        with self.assertRaisesRegex(TronRedisUnavailable, "event_index"):
            self.replay(TX)

        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 100)
        self.assertFalse(self.store.records("events"))

    def test_scanner_rejects_dangling_alert_pointer_before_advancing_cursor(self):
        key = f"{self.address.pk}:authorization_changed:{TX.lower()}:2"
        self.store.atomic(lambda txn: txn.put("alert_index", key, {"id": 42}))

        with self.assertRaisesRegex(TronRedisUnavailable, "alert_index"):
            self.replay(TX)

        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 100)
        self.assertFalse(self.store.records("alerts"))

    def test_scanner_rolls_back_invalid_source_identity_types(self):
        # 布尔值和浮点数可能与整数相等，但不能据此跳过当前事件或告警。
        for collection, index, key, source, invalid_fields in (
            ("events", "event_index", f"{TX.lower()}:0", self.event,
             (("event_index", False), ("event_index", 0.0))),
            ("alerts", "alert_index", f"{self.address.pk}:authorization_changed:{TX.lower()}:2",
             {**self.alert, "alert_type": "authorization_changed"},
             (("event_index", 2.0), ("address", float(self.address.pk)))),
        ):
            for field, invalid in (("id", None), ("id", True), ("id", 1.0), *invalid_fields):
                with self.subTest(index=index, field=field, invalid=invalid):
                    self.store = MemoryTronStore()

                    def seed(txn):
                        txn.put(collection, 1, {**source, "id": 1, field: invalid})
                        txn.reserve_id(collection, 1)
                        txn.put(index, key, {"id": 1})
                        txn.put("meta", "initialized", {"version": 1, "mainnet_cursor_established": True})
                        txn.put("cursor", "mainnet", {"next_block": 100, "last_scanned_block": 99})

                    self.store.atomic(seed)
                    before = deepcopy(self.store._rows)
                    before_sequences = self.store._sequences.copy()
                    with self.assertRaisesRegex(TronRedisUnavailable, index):
                        self.replay(TX)
                    after = deepcopy(self.store._rows)
                    self.assertEqual(after, before)
                    self.assertEqual(self.store._sequences, before_sequences)

    def test_scanner_accepts_pointer_to_the_same_source_record_as_idempotent(self):
        def seed(txn):
            txn.put("events", 7, {**self.event, "id": 7})
            txn.put("event_index", f"{TX.lower()}:0", {"id": 7})
            txn.put("alerts", 8, {
                "id": 8, "address": self.address.pk, "alert_type": "authorization_changed",
                "tx_id": TX, "event_index": 2,
            })
            txn.put("alert_index", f"{self.address.pk}:authorization_changed:{TX.lower()}:2", {"id": 8})

        self.store.atomic(seed)
        result = self.replay(TX)

        self.assertEqual((result["events"], result["alerts"]), (2, 0))
        self.assertEqual(len(self.store.records("events")), 2)
        self.assertEqual(len(self.store.records("alerts")), 1)

    def test_scanner_rejects_index_source_without_matching_record_id(self):
        def seed(txn):
            txn.put("events", 7, {**self.event})
            txn.put("event_index", f"{TX.lower()}:0", {"id": 7})
            txn.put("alerts", 8, {
                "address": self.address.pk, "alert_type": "authorization_changed",
                "tx_id": TX, "event_index": 2,
            })
            txn.put("alert_index", f"{self.address.pk}:authorization_changed:{TX.lower()}:2", {"id": 8})

        self.store.atomic(seed)
        with self.assertRaisesRegex(TronRedisUnavailable, "event_index"):
            self.replay(TX)
        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 100)

        self.store.atomic(lambda txn: txn.put("events", 7, {**self.event, "id": 7}))
        with self.assertRaisesRegex(TronRedisUnavailable, "alert_index"):
            self.replay(TX)
        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 100)

    def test_retry_rechecks_source_and_skips_changed_transaction_without_double_counting(self):
        self.store.atomic(lambda txn: txn.put("events", 1, {**self.event, "id": 1}))
        original = self.store.atomic

        def replay(callback):
            def retry(txn):
                with self.assertNumQueries(0):
                    callback(deepcopy(txn))
                    txn.put("events", 1, {**self.event, "id": 1, "tx_id": "ef" * 32})
                    return callback(txn)
            return original(retry)

        with patch.object(self.store, "atomic", side_effect=replay):
            output = self.repair(apply=True)
        self.assertIn("来源已变化", output)
        self.assertIn("已补 0", output)
        self.assertFalse(self.store.records("event_index"))
        self.assertFalse(self.store.records("events_by_tx"))

    def test_dangling_transaction_bucket_is_never_overwritten_or_scanned_past(self):
        self.store.atomic(lambda txn: txn.put("events_by_tx", TX.lower(), {"event_ids": [42]}))
        with self.assertRaisesRegex(TronRedisUnavailable, "交易索引与事件不符"):
            self.replay(TX)
        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 100)
        self.assertFalse(self.store.records("events"))
        self.store.atomic(lambda txn: txn.put("events", 3, {**self.event, "id": 3}))
        self.assertIn("events_by_tx 指向冲突", self.repair(apply=True))
        self.assertEqual(self.store.get("events_by_tx", TX.lower()), {"event_ids": [42]})

    def test_batch_failure_leaves_prior_commits_intact_and_is_resumable(self):
        for i in (1, 2):
            self.store.atomic(lambda txn: txn.put("events", i, {**self.event, "id": i, "tx_id": f"{i:064x}"}))
        original = self.store.atomic
        calls = 0

        def interrupted(callback):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise TronRedisUnavailable("暂时不可用")
            return original(callback)

        with (
            patch("botcore.tron.index_repair._BATCH_SIZE", 1),
            patch.object(self.store, "atomic", side_effect=interrupted),
            self.assertRaises(CommandError),
        ):
            self.repair(apply=True)
        self.assertEqual(len(self.store.records("event_index")), 1)
        self.repair(apply=True)
        self.assertEqual(len(self.store.records("event_index")), 2)
        self.assertEqual(len(self.store.records("events_by_tx")), 2)
