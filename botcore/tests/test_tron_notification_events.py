from copy import deepcopy
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.test import TestCase

from botcore.commerce.recharges import ShopReceivingAddress
from botcore.models import (
    BarkBinding,
    TelegramBot,
    TelegramUser,
    TronAddress,
    TronAlert,
    TronNotification,
    TronSubscription,
    TronTransferEvent,
)
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address
from botcore.tron.monitoring import apply_snapshot, poll_enabled_addresses
from botcore.tron.providers import TronSnapshot
from botcore.tron.redis_store import TronRedisUnavailable
from botcore.tron.scan_cursor import load_scan_cursor
from botcore.tron.scanner import scan_blocks


SENDER_HEX = "41" + "00" * 20
RECIPIENT_HEX = "41" + "00" * 19 + "01"
MAINNET_USDT_HEX = "41a614f803b6fd780986a42c78ec9c7f77e6ded13c"


class FakeTransferBlockProvider:
    def __init__(self, transaction: dict, block_time: datetime | None, *, height: int = 100):
        self.height = height
        self.block = {"transactions": [transaction]}
        if block_time is not None:
            self.block["block_header"] = {"raw_data": {"timestamp": int(block_time.timestamp() * 1000)}}

    def get_latest_block_number(self) -> int:
        return self.height

    def get_block(self, number: int) -> dict:
        return self.block


def native_transfer(recipient: str = RECIPIENT_HEX, *, sender: str = SENDER_HEX, amount: int = 1_000_000) -> dict:
    return {
        "txID": "native-transfer",
        "ret": [{"contractRet": "SUCCESS"}],
        "raw_data": {"contract": [{
            "type": "TransferContract",
            "parameter": {"value": {"owner_address": sender, "to_address": recipient, "amount": amount}},
        }]},
    }


def usdt_transfer(contract: str = MAINNET_USDT_HEX, *, amount: int = 1_000_000) -> dict:
    value = {
        "owner_address": SENDER_HEX,
        "contract_address": contract,
        "data": f"a9059cbb{RECIPIENT_HEX[2:]:0>64}{amount:064x}",
    }
    return {
        "txID": "usdt-transfer",
        "ret": [{"contractRet": "SUCCESS"}],
        "raw_data": {"contract": [{"type": "TriggerSmartContract", "parameter": {"value": value}}]},
    }


class TronNotificationEventTests(TestCase):
    def setUp(self):
        self.store = MemoryTronStore()
        self.block_time = datetime(2026, 12, 11, 1, tzinfo=UTC)
        self.started_at = self.block_time - timedelta(minutes=1)
        self.bot = TelegramBot.objects.create(name="Bot A", telegram_id=101, enabled=True)
        self.user = TelegramUser.objects.create(telegram_id=201)
        self.address = TronAddress.objects.create(address=hex_to_address(RECIPIENT_HEX), admin_managed=False)

    def subscribe(self, *, bot=None, user=None, address=None, **fields) -> TronSubscription:
        bot = bot or self.bot
        return TronSubscription.objects.create(
            bot=bot,
            telegram_bot_id=bot.telegram_id,
            user=user or self.user,
            address=address or self.address,
            **fields,
        )

    def atomic_replaying_without_sql(self, callback):
        def run(txn):
            with self.assertNumQueries(0):
                # 模拟第一次提交冲突，只提交第二次运行的结果。
                callback(deepcopy(txn))
                return callback(txn)

        return MemoryTronStore.atomic(self.store, run)

    def test_bark_only_fans_out_to_enabled_owner_and_merges_before_queueing(self):
        owner = self.subscribe(transfer_started_at=self.started_at)
        other_bot = TelegramBot.objects.create(name="Bot B", telegram_id=102, enabled=True)
        self.subscribe(bot=other_bot, transfer_started_at=self.started_at)
        other = TelegramUser.objects.create(telegram_id=202)
        self.subscribe(user=other, transfer_started_at=self.started_at)
        self.subscribe(user=TelegramUser.objects.create(telegram_id=203), transfer_started_at=self.started_at)
        binding = BarkBinding.objects.create(
            bot=self.bot, telegram_bot_id=101, user=self.user, device_key="synthetic-bark-key",
            enabled_since=self.started_at,
        )
        # 旧机器人身份和已暂停的绑定均不能收取新通知。
        for bot_id, enabled in [(101, False), (103, True)]:
            BarkBinding.objects.create(
                bot=self.bot, telegram_bot_id=bot_id, user=other, device_key="fake-bark-key", enabled=enabled,
                enabled_since=self.started_at,
            )
        combined = {**native_transfer(), "txID": "ab" * 32}
        combined["raw_data"]["contract"].extend(usdt_transfer()["raw_data"]["contract"])
        block = FakeTransferBlockProvider(combined, self.block_time)
        with patch.object(self.store, "atomic", side_effect=self.atomic_replaying_without_sql):
            scan_blocks(block, store=self.store)

        self.assertEqual(len(self.store.records("notifications")), 4)
        task, = self.store.records("bark_notifications")
        telegram = self.store.get("notifications", task["id"])
        self.assertEqual(telegram["subscription_id"], owner.pk)
        self.assertEqual(len(telegram["asset_event_ids"]), 2)
        self.assertNotIn("bark_version", telegram)
        self.assertEqual(task, {
            "id": telegram["id"], "version": binding.version.hex, "status": "pending",
            "next_attempt_at": telegram["next_attempt_at"], "attempts": 0, "lease_id": None, "lease_until": None,
        })
        self.store.atomic(lambda txn: txn.put("cursor", "mainnet", {"next_block": 100, "last_scanned_block": 99}))
        scan_blocks(block, store=self.store)
        self.assertEqual(self.store.records("bark_notifications"), [task])

    def test_resource_bark_uses_current_binding_and_obeys_subscription_threshold(self):
        self.subscribe(resource_started_at=self.started_at, energy_threshold=5)
        binding = BarkBinding.objects.create(
            bot=self.bot, telegram_bot_id=101, user=self.user, device_key="synthetic-bark-key",
            enabled_since=self.started_at,
        )
        with patch.object(self.store, "atomic", side_effect=self.atomic_replaying_without_sql):
            for index, energy in enumerate([100, 99, 94, 89]):
                if index == 3:
                    binding.delete()
                self.apply_resource_snapshot(
                    TronSnapshot(balance_sun=0, resource_state={"energy_available": energy}),
                    checked_at=self.block_time + timedelta(seconds=index),
                )
        first, second = self.store.records("notifications")
        task, = self.store.records("bark_notifications")
        self.assertEqual(task["id"], first["id"])
        self.assertEqual(task["version"], binding.version.hex)
        self.assertNotEqual(task["id"], second["id"])

    def test_confirmed_mainnet_usdt_fans_out_per_address_and_respects_time_and_threshold(self):
        second_bot = TelegramBot.objects.create(name="Bot B", telegram_id=102, enabled=True)
        sender = TronAddress.objects.create(address=hex_to_address(SENDER_HEX), admin_managed=False)
        income = self.subscribe(
            transfer_started_at=self.started_at, usdt_threshold_sun=1_000_000, incoming_only=True,
        )
        second_income = self.subscribe(bot=second_bot, transfer_started_at=self.started_at, usdt_threshold_sun=1_000_000)
        expense = self.subscribe(address=sender, transfer_started_at=self.started_at, usdt_threshold_sun=1_000_000)
        self.subscribe(
            bot=second_bot, address=sender, transfer_started_at=self.started_at,
            usdt_threshold_sun=1_000_000, incoming_only=True,
        )
        self.subscribe(
            user=TelegramUser.objects.create(telegram_id=202),
            transfer_started_at=self.block_time,
            usdt_threshold_sun=1,
        )
        self.subscribe(
            user=TelegramUser.objects.create(telegram_id=203),
            transfer_started_at=self.started_at,
            usdt_threshold_sun=1_000_001,
        )
        block = FakeTransferBlockProvider(usdt_transfer(), self.block_time)

        scan_blocks(block, confirmations=0, batch_size=1, store=self.store)
        before_replay = self.store.records("transfer_daily")
        self.assertEqual(len(before_replay), 5)  # 仅排除在本区块时间才开始监听的订阅。
        self.store.atomic(lambda txn: txn.put("cursor", "mainnet", {
            "next_block": 100, "last_scanned_block": 99,
        }))
        scan_blocks(block, confirmations=0, batch_size=1, store=self.store)

        event, = self.store.records("events")
        self.assertEqual(event["currency"], "USDT")
        rows = {row["subscription_id"]: row for row in self.store.records("notifications")}
        self.assertEqual(rows.keys(), {income.pk, second_income.pk, expense.pk})
        for notification in rows.values():
            self.assertEqual(notification["source_id"], event["id"])
            self.assertEqual(notification["kind"], TronNotification.Kind.TRANSFER)
            self.assertEqual(datetime.fromisoformat(notification["observed_at"]), self.block_time)
        self.assertIn("收入 1 USDT", rows[income.pk]["text"])
        self.assertIn("支出 1 USDT", rows[expense.pk]["text"])
        self.assertEqual(rows[income.pk]["daily_totals"], {"income_sun": 1_000_000, "expense_sun": 0})
        self.assertEqual(rows[second_income.pk]["daily_totals"], rows[income.pk]["daily_totals"])
        self.assertEqual(rows[expense.pk]["daily_totals"], {"income_sun": 0, "expense_sun": 1_000_000})
        self.assertEqual(self.store.records("transfer_daily"), before_replay)
        self.assertFalse(TronTransferEvent.objects.exists())
        self.assertFalse(TronNotification.objects.exists())

    def test_block_loads_address_subscription_and_shop_config_once_before_redis_retries(self):
        subscription = self.subscribe(transfer_started_at=self.started_at, trx_threshold_sun=1_000_000)
        ShopReceivingAddress.objects.create(bot=self.bot, telegram_bot_id=self.bot.telegram_id, address=self.address.address)
        block = FakeTransferBlockProvider({**native_transfer(), "txID": "ab" * 32}, self.block_time)
        block.block["transactions"].append({**native_transfer(), "txID": "cd" * 32})

        # 排除首次游标定位，区块快照分别读取地址、订阅、商城收款配置和充值订单。
        load_scan_cursor(self.store, 100)
        with (
            patch.object(self.store, "atomic", side_effect=self.atomic_replaying_without_sql),
            self.assertNumQueries(4),
        ):
            result = scan_blocks(block, confirmations=0, batch_size=1, store=self.store)

        self.assertEqual(result["matched"], 2)
        self.assertEqual(result["notifications"], 2)
        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 101)
        notifications = self.store.records("notifications")
        self.assertEqual([notice["subscription_id"] for notice in notifications], [subscription.pk, subscription.pk])
        self.assertCountEqual([notice["source_id"] for notice in notifications], [1, 2])
        self.assertEqual([notice["daily_totals"]["income_sun"] for notice in notifications], [1_000_000, 2_000_000])

    def test_daily_totals_include_silent_transfers_and_separate_currencies(self):
        self.subscribe(transfer_started_at=self.started_at, incoming_only=True)
        block = FakeTransferBlockProvider(native_transfer(amount=1), self.block_time)
        block.block["transactions"].extend([
            {**native_transfer(SENDER_HEX, sender=RECIPIENT_HEX), "txID": "ab" * 32},
            usdt_transfer(),
            {**native_transfer(), "txID": "cd" * 32},
        ])

        scan_blocks(block, store=self.store)

        usdt, trx = self.store.records("notifications")
        self.assertEqual(usdt["daily_totals"], {"income_sun": 1_000_000, "expense_sun": 0})
        self.assertEqual(trx["daily_totals"], {"income_sun": 1_000_001, "expense_sun": 1_000_000})

    def test_daily_totals_roll_over_at_shanghai_midnight_and_reset_on_resume_or_contract_change(self):
        subscription = self.subscribe(transfer_started_at=self.started_at)
        midnight = self.block_time.replace(hour=16)  # 上海零点对应前一天的 UTC 16 点。

        def scan(height, offset, contract=MAINNET_USDT_HEX):
            tx = {**usdt_transfer(contract), "txID": f"{height:064x}"}
            block = FakeTransferBlockProvider(tx, midnight + timedelta(seconds=offset), height=height)
            block.usdt_contract = hex_to_address(contract)
            scan_blocks(block, store=self.store)

        scan(100, -1)
        scan(101, 0)
        scan(102, 1)
        TronSubscription.objects.filter(pk=subscription.pk).update(transfer_started_at=midnight + timedelta(seconds=2))
        scan(103, 3)
        scan(104, 4, "41" + "02" * 20)

        self.assertEqual(len(self.store.records("transfer_daily")), 1)
        self.assertEqual(
            [notice["daily_totals"]["income_sun"] for notice in self.store.records("notifications")],
            [1_000_000, 1_000_000, 2_000_000, 1_000_000, 1_000_000],
        )

    def test_invalid_daily_totals_leave_the_new_block_pending(self):
        subscription = self.subscribe(transfer_started_at=self.started_at)
        self.store.atomic(lambda txn: txn.put("transfer_daily", f"{subscription.pk}:TRX", {
            "period": {"day": "2026-12-11", "started_at": self.started_at.isoformat(), "contract": ""},
            "totals": {"income_sun": False, "expense_sun": 0},
        }))
        with self.assertRaisesMessage(TronRedisUnavailable, "转账日统计记录格式无效"):
            scan_blocks(FakeTransferBlockProvider(native_transfer(), self.block_time), store=self.store)
        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 100)
        self.assertFalse(self.store.records("events"))
        self.assertFalse(self.store.records("notifications"))

    def test_invalid_daily_period_preserves_block_and_retries_without_resetting_totals(self):
        subscription = self.subscribe(transfer_started_at=self.started_at)
        key = f"{subscription.pk}:TRX"
        scan_blocks(FakeTransferBlockProvider(native_transfer(), self.block_time), store=self.store)
        saved = self.store.get("transfer_daily", key)
        period = saved["period"]
        second = FakeTransferBlockProvider({**native_transfer(), "txID": "second"}, self.block_time, height=101)
        for invalid in (
            {"day": period["day"], "started_at": period["started_at"]},
            {**period, "day": "2026-02-30"},
            {**period, "day": "20261211"},
            {**period, "started_at": "2026-12-11T00:59:00"},
            {**period, "started_at": None},
            {**period, "contract": hex_to_address(MAINNET_USDT_HEX)},
        ):
            with self.subTest(period=invalid):
                broken = {**saved, "period": invalid}
                self.store.atomic(lambda txn: txn.put("transfer_daily", key, broken))
                with self.assertRaisesMessage(TronRedisUnavailable, "转账日统计记录格式无效"):
                    scan_blocks(second, store=self.store)
                self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 101)
                self.assertEqual(self.store.get("transfer_daily", key), broken)
                self.assertEqual(len(self.store.records("events")), 1)
                self.assertEqual(len(self.store.records("notifications")), 1)

        self.store.atomic(lambda txn: txn.put("transfer_daily", key, saved))
        self.assertEqual(scan_blocks(second, store=self.store)["notifications"], 1)
        self.assertEqual(scan_blocks(second, store=self.store)["notifications"], 0)
        self.assertEqual(self.store.get("transfer_daily", key)["totals"]["income_sun"], 2_000_000)
        self.assertEqual(self.store.records("notifications")[-1]["daily_totals"]["income_sun"], 2_000_000)

    def test_daily_usdt_totals_reject_missing_or_invalid_token_addresses(self):
        subscription = self.subscribe(transfer_started_at=self.started_at)
        key = f"{subscription.pk}:USDT"
        for contract in ("", None, "T" * 34):
            with self.subTest(contract=contract):
                self.store.atomic(lambda txn: txn.put("transfer_daily", key, {
                    "period": {"day": "2026-12-11", "started_at": self.started_at.isoformat(), "contract": contract},
                    "totals": {"income_sun": 1_000_000, "expense_sun": 0},
                }))
                with self.assertRaisesMessage(TronRedisUnavailable, "转账日统计记录格式无效"):
                    scan_blocks(FakeTransferBlockProvider(usdt_transfer(), self.block_time), store=self.store)
                self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 100)
                self.assertFalse(self.store.records("events"))
                self.assertFalse(self.store.records("notifications"))

    def test_transfer_with_missing_block_time_does_not_notify(self):
        self.subscribe(transfer_started_at=self.started_at, trx_threshold_sun=1)

        scan_blocks(FakeTransferBlockProvider(native_transfer(), None), confirmations=0, batch_size=1, store=self.store)

        event, = self.store.records("events")
        self.assertIsNone(event["block_timestamp"])
        self.assertFalse(self.store.records("transfer_daily"))
        self.assertFalse(self.store.records("notifications"))
        self.assertFalse(TronTransferEvent.objects.exists())
        self.assertFalse(TronNotification.objects.exists())

    def test_self_transfer_enqueues_once_and_rolls_back_with_cursor_on_failure(self):
        address = TronAddress.objects.create(address=hex_to_address(SENDER_HEX), admin_managed=False)
        self.subscribe(
            address=address, transfer_started_at=self.started_at, trx_threshold_sun=1_000_000, incoming_only=True,
        )
        self.store.atomic(lambda txn: txn.put("cursor", "mainnet", {
            "next_block": 100, "last_scanned_block": 99,
        }))
        block = FakeTransferBlockProvider(native_transfer(SENDER_HEX), self.block_time)
        # 自转账后还有一笔静默支出，提交失败时其日统计也要回滚。
        block.block["transactions"].append({**native_transfer(), "txID": "ab" * 32})
        load_scan_cursor(self.store, 100)

        with patch.object(self.store, "_commit", side_effect=RuntimeError("cursor write failed")):
            with self.assertRaisesRegex(RuntimeError, "cursor write failed"):
                scan_blocks(block, confirmations=0, batch_size=1, store=self.store)

        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 100)
        self.assertFalse(self.store.records("events"))
        self.assertFalse(self.store.records("transfer_daily"))
        self.assertFalse(self.store.records("notifications"))
        self.assertFalse(TronTransferEvent.objects.exists())
        self.assertFalse(TronNotification.objects.exists())

        scan_blocks(block, confirmations=0, batch_size=1, store=self.store)

        notice, = self.store.records("notifications")
        self.assertIn("自转账 1 TRX", notice["text"])
        self.assertEqual(notice["daily_totals"], {"income_sun": 0, "expense_sun": 0})
        self.assertEqual(len(self.store.records("transfer_daily")), 1)

    def apply_resource_snapshot(self, snapshot, *, checked_at):
        with patch("botcore.tron.monitoring.get_tron_store", return_value=self.store):
            return apply_snapshot(self.address, snapshot, checked_at=checked_at)

    def test_resources_use_post_subscription_baseline_then_absolute_deltas(self):
        self.subscribe(resource_started_at=self.started_at, energy_threshold=5, bandwidth_threshold=7)
        self.subscribe(
            user=TelegramUser.objects.create(telegram_id=202),
            resource_started_at=self.started_at,
            energy_threshold=6,
            bandwidth_threshold=8,
        )
        old = TronSnapshot(balance_sun=0, resource_state={"energy_available": 20, "bandwidth_available": 20})
        baseline = TronSnapshot(balance_sun=0, resource_state={"energy_available": 15, "bandwidth_available": 27})
        changed = TronSnapshot(balance_sun=0, resource_state={"energy_available": 10, "bandwidth_available": 34})

        self.apply_resource_snapshot(old, checked_at=self.started_at - timedelta(seconds=1))
        self.apply_resource_snapshot(baseline, checked_at=self.block_time)

        self.assertEqual(len(self.store.records("alerts")), 1)
        self.assertEqual(self.store.records("notifications"), [])

        sampled_at = self.block_time + timedelta(minutes=1)
        with patch.object(self.store, "atomic", side_effect=self.atomic_replaying_without_sql):
            self.apply_resource_snapshot(changed, checked_at=sampled_at)
        self.apply_resource_snapshot(changed, checked_at=sampled_at + timedelta(minutes=1))

        notification, = self.store.records("notifications")
        self.assertEqual(notification["kind"], TronNotification.Kind.RESOURCE)
        self.assertEqual(notification["observed_at"], sampled_at.isoformat())
        self.assertIn("可用能量：15 → 10（-5）", notification["text"])
        self.assertIn("可用带宽：27 → 34（+7）", notification["text"])
        self.assertFalse(TronAlert.objects.exists())
        self.assertFalse(TronNotification.objects.exists())

    def test_resource_notification_survives_sql_snapshot_retry_without_duplication(self):
        self.subscribe(resource_started_at=self.started_at, energy_threshold=1)
        initial = TronSnapshot(balance_sun=0, resource_state={"energy_available": 10})
        changed = TronSnapshot(balance_sun=0, resource_state={"energy_available": 8})
        self.apply_resource_snapshot(initial, checked_at=self.started_at)

        with patch.object(TronAddress, "save", side_effect=RuntimeError("snapshot write failed")):
            with self.assertRaisesRegex(RuntimeError, "snapshot write failed"):
                self.apply_resource_snapshot(changed, checked_at=self.block_time)

        self.address.refresh_from_db()
        self.assertEqual(self.address.resource_sampled_at, self.started_at)
        self.assertEqual(self.address.resource_snapshot, initial.resource_state)
        self.assertEqual(len(self.store.records("alerts")), 1)
        self.assertEqual(len(self.store.records("notifications")), 1)

        self.apply_resource_snapshot(changed, checked_at=self.block_time)

        self.address.refresh_from_db()
        self.assertEqual(self.address.resource_sampled_at, self.block_time)
        self.assertEqual(len(self.store.records("alerts")), 1)
        self.assertEqual(len(self.store.records("notifications")), 1)
        self.assertFalse(TronAlert.objects.exists())
        self.assertFalse(TronNotification.objects.exists())

    def test_redis_failure_leaves_sql_snapshot_at_the_previous_sample(self):
        initial = TronSnapshot(balance_sun=10, resource_state={"energy_available": 10})
        changed = TronSnapshot(balance_sun=20, resource_state={"energy_available": 8})
        self.apply_resource_snapshot(initial, checked_at=self.started_at)

        with patch.object(self.store, "atomic", side_effect=TronRedisUnavailable):
            with self.assertRaises(TronRedisUnavailable):
                self.apply_resource_snapshot(changed, checked_at=self.block_time)

        self.address.refresh_from_db()
        self.assertEqual(self.address.balance_sun, 10)
        self.assertEqual(self.address.resource_sampled_at, self.started_at)
        self.assertEqual(self.store.records("alerts"), [])

    def test_manual_check_on_a_disabled_address_updates_snapshot_without_notification(self):
        self.subscribe(resource_started_at=self.started_at, energy_threshold=1)
        initial = TronSnapshot(balance_sun=0, resource_state={"energy_available": 10})
        changed = TronSnapshot(balance_sun=0, resource_state={"energy_available": 8})
        self.apply_resource_snapshot(initial, checked_at=self.started_at)
        TronAddress.objects.filter(pk=self.address.pk).update(enabled=False)

        self.apply_resource_snapshot(changed, checked_at=self.block_time)

        self.address.refresh_from_db()
        self.assertEqual(self.address.resource_snapshot, changed.resource_state)
        self.assertEqual(len(self.store.records("alerts")), 1)
        self.assertEqual(self.store.records("notifications"), [])

    def test_scheduled_snapshot_rechecks_after_last_subscription_is_disabled(self):
        subscription = self.subscribe(resource_started_at=self.started_at)

        class DisableDuringFetch:
            def get_snapshot(self, address: str) -> TronSnapshot:
                TronSubscription.objects.filter(pk=subscription.pk).update(resource_started_at=None)
                return TronSnapshot(balance_sun=25, resource_state={"energy_available": 10})

        result = poll_enabled_addresses(DisableDuringFetch())

        self.assertEqual(result, {"checked": 1, "updated": 0, "errors": 0})
        self.address.refresh_from_db()
        self.assertEqual(self.address.balance_sun, 0)
        self.assertIsNone(self.address.resource_sampled_at)
        self.assertEqual(poll_enabled_addresses(DisableDuringFetch())["checked"], 0)
