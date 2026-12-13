from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings

from botcore.commerce.models import ShopLedgerEntry
from botcore.commerce.recharges import ShopReceivingAddress, recharge_receipt_options, submit_recharge
from botcore.commerce.services import ShopOwner
from botcore.models import TelegramBot, TelegramUser, TronAddress, TronSubscription
from botcore.tests.test_tron_notification_events import (
    RECIPIENT_HEX,
    FakeTransferBlockProvider,
    native_transfer,
    usdt_transfer,
)
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address
from botcore.tron.providers import DEFAULT_USDT_CONTRACT
from botcore.tron.scanner import scan_blocks


@override_settings(TRON_REDIS_URL="redis://example.test/0")
class ScanAssetTests(TestCase):
    tx_id = "ab" * 32
    custom_hex = "41" + "02" * 20

    def setUp(self):
        self.store = MemoryTronStore()
        self.bot = TelegramBot.objects.create(name="商城", telegram_id=101)
        self.user = TelegramUser.objects.create(telegram_id=201)
        self.address = hex_to_address(RECIPIENT_HEX)
        self.time = datetime(2026, 12, 11, 1, tzinfo=UTC)
        transfer = {**usdt_transfer(), "txID": self.tx_id.upper()}
        custom = usdt_transfer()["raw_data"]["contract"][0]
        custom["parameter"]["value"]["contract_address"] = self.custom_hex
        transfer["raw_data"]["contract"].append(custom)
        self.provider = FakeTransferBlockProvider(transfer, self.time)
        self.provider.usdt_contract = hex_to_address(self.custom_hex)

    def subscribe(self):
        TronSubscription.objects.create(
            bot=self.bot, telegram_bot_id=self.bot.telegram_id, user=self.user,
            address=TronAddress.objects.create(address=self.address, admin_managed=False),
            transfer_started_at=self.time - timedelta(minutes=1), trx_threshold_sun=1, usdt_threshold_sun=1,
        )

    def submit_claim(self):
        ShopReceivingAddress.objects.create(
            bot=self.bot, telegram_bot_id=self.bot.telegram_id, address=self.address,
        )
        return submit_recharge(ShopOwner(self.bot.pk, self.bot.telegram_id, self.user.telegram_id), tx_id=self.tx_id)

    def test_custom_subscription_and_shop_split_one_transaction_by_contract(self):
        self.subscribe()
        claim = self.submit_claim()
        contracts = self.provider.block["transactions"][0]["raw_data"]["contract"]
        contracts.extend(native_transfer()["raw_data"]["contract"])

        result = scan_blocks(self.provider, store=self.store)

        self.assertEqual(result["matched"], 3)
        self.assertEqual(result["notifications"], 1)
        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 101)
        events = {event["event_index"]: event for event in self.store.records("events")}
        self.assertEqual(events[0]["contract_address"], DEFAULT_USDT_CONTRACT)
        self.assertEqual(events[1]["contract_address"], self.provider.usdt_contract)
        self.assertEqual(events[2]["currency"], "TRX")
        notice, = self.store.records("notifications")
        self.assertEqual(notice["asset_event_ids"], [events[1]["id"], events[2]["id"]])
        self.assertNotIn(events[0]["id"], notice["asset_event_ids"])
        self.assertEqual(len(self.store.records("notification_index")), 2)
        with patch("botcore.commerce.recharges.get_tron_store", return_value=self.store):
            options, legacy = recharge_receipt_options(claim)
        self.assertFalse(legacy)
        self.assertEqual([(row.event_index, row.currency) for row in options], [(0, "USDT"), (2, "TRX")])
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_pending_claim_keeps_only_mainnet_transfer_to_original_address_after_move(self):
        self.submit_claim()
        ShopReceivingAddress.objects.update(address=hex_to_address("41" + "03" * 20))
        self.provider.block["transactions"].append({**usdt_transfer(), "txID": "cd" * 32})

        result = scan_blocks(self.provider, store=self.store)

        self.assertEqual(result["matched"], 1)
        event, = self.store.records("events")
        self.assertEqual((event["tx_id"], event["event_index"]), (self.tx_id.upper(), 0))
        self.assertEqual(self.store.get("events_by_tx", self.tx_id), {"event_ids": [event["id"]]})
        self.assertFalse(self.store.records("notifications"))
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_custom_subscription_alone_does_not_collect_mainnet_usdt(self):
        self.subscribe()
        scan_blocks(self.provider, store=self.store)
        event, = self.store.records("events")
        self.assertEqual(event["event_index"], 1)
        notice, = self.store.records("notifications")
        self.assertEqual(notice["source_id"], event["id"])

    def test_default_contract_shared_by_both_paths_is_saved_and_notified_once(self):
        self.provider.usdt_contract = DEFAULT_USDT_CONTRACT
        self.subscribe()
        self.submit_claim()
        result = scan_blocks(self.provider, store=self.store)
        self.assertEqual((result["events"], result["matched"], result["notifications"]), (1, 1, 1))
        event, = self.store.records("events")
        self.assertEqual(event["event_index"], 0)
        notice, = self.store.records("notifications")
        self.assertEqual(notice["source_id"], event["id"])
