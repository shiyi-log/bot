from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import OperationalError, connection, connections, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient

from botcore.commerce.models import ShopAccount, ShopLedgerEntry, ShopProduct
from botcore.commerce.recharges import (
    RechargeError,
    ShopReceivingAddress,
    ShopRechargeRequest,
    confirm_recharge,
    get_receiving_address,
    list_recharges,
    recharge_history,
    reject_recharge,
    submit_recharge,
)
from botcore.commerce.services import ShopOwner, list_ledger_entries, place_order, shop_summary
from botcore.models import TelegramBot, TelegramUser, TronAddress, TronTransferEvent
from botcore.tests.test_tron_notification_events import (
    RECIPIENT_HEX,
    SENDER_HEX,
    FakeTransferBlockProvider,
    native_transfer,
    usdt_transfer,
)
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address
from botcore.tron.scan_cursor import load_scan_cursor
from botcore.tron.scanner import scan_blocks


@override_settings(TRON_REDIS_URL="")
class ShopRechargeTests(TestCase):
    txid = "a0" * 32

    def setUp(self):
        self.bot = TelegramBot.objects.create(name="Shop", telegram_id=101)
        self.user = TelegramUser.objects.create(telegram_id=201)
        self.other = TelegramUser.objects.create(telegram_id=202)
        self.owner = ShopOwner(self.bot.pk, 101, 201)
        self.other_owner = ShopOwner(self.bot.pk, 101, 202)
        self.address = hex_to_address(RECIPIENT_HEX)
        self.receiving = ShopReceivingAddress.objects.create(
            bot=self.bot, telegram_bot_id=101, address=self.address,
        )
        self.admin = get_user_model().objects.create_superuser(username="shop-reviewer")

    def observe_transfer(self):
        return TronTransferEvent.objects.create(
            tx_id=self.txid.upper(), event_index=0, block_number=80, currency="TRX",
            from_address=hex_to_address(SENDER_HEX), to_address=self.address, amount_sun=1_000_000,
        )

    def test_wallet_histories_are_filterable_newest_first_and_scoped_to_one_owner(self):
        first = submit_recharge(self.owner, tx_id=self.txid)
        self.observe_transfer()
        confirm_recharge(first.pk, event_index=0, reviewed_by=self.admin, verified=True)
        pending = submit_recharge(self.owner, tx_id="b1" * 32)
        product = ShopProduct.objects.create(bot=self.bot, name="测试商品", currency="TRX", price_sun=100)
        place_order(
            self.owner, product_id=product.pk, quantity=1, expected_product_name=product.name,
            expected_currency=product.currency, expected_price_sun=product.price_sun, request_id=uuid4(),
        )

        history = recharge_history(self.owner)
        self.assertEqual(history.filter(status=ShopRechargeRequest.Status.PENDING).count(), 1)
        self.assertEqual(list(history), [pending, first])
        self.assertEqual(list(list_recharges(self.owner, offset=1, limit=1)), [first])
        ledger = list_ledger_entries(self.owner)
        self.assertEqual(ledger.filter(kind=ShopLedgerEntry.Kind.ORDER).count(), 1)
        self.assertEqual(list(ledger.values_list("amount_sun", flat=True)), [-100, 1_000_000])

        replacement = ShopOwner(self.bot.pk, 102, 201)
        other_shop = ShopOwner(TelegramBot.objects.create(name="另一商城").pk, 101, 201)
        for outsider in (self.other_owner, replacement, other_shop):
            with self.subTest(owner=outsider):
                self.assertFalse(recharge_history(outsider).exists())
                self.assertFalse(list_ledger_entries(outsider).exists())
        self.assertEqual(ShopAccount.objects.count(), 1)

    def test_changed_address_refuses_new_claim_but_preserves_existing_claim(self):
        original = get_receiving_address(self.owner)
        self.assertEqual(original, self.address)
        first = submit_recharge(self.owner, tx_id=self.txid, expected_address=original)
        replacement = hex_to_address(SENDER_HEX)
        ShopReceivingAddress.objects.filter(pk=self.receiving.pk).update(address=replacement)
        self.assertEqual(get_receiving_address(self.owner), replacement)
        with self.assertRaises(RechargeError) as error:
            submit_recharge(self.owner, tx_id="b1" * 32, expected_address=original)
        self.assertEqual(error.exception.code, "address_changed")
        replay = submit_recharge(self.owner, tx_id=self.txid.upper(), expected_address=original)
        self.assertEqual(replay.pk, first.pk)
        self.assertEqual(replay.receiving_address, original)
        self.assertEqual(recharge_history(self.owner).count(), 1)
        fresh = submit_recharge(self.owner, tx_id="b1" * 32, expected_address=replacement)
        self.assertEqual(fresh.receiving_address, replacement)

    def test_unavailable_or_invalid_receiving_address_is_hidden_and_rolls_back_submission(self):
        for enabled, address in ((False, self.address), (True, "T" * 34)):
            with self.subTest(enabled=enabled):
                ShopReceivingAddress.objects.filter(pk=self.receiving.pk).update(address=address, enabled=enabled)
                self.assertIsNone(get_receiving_address(self.owner))
                with self.assertRaises(RechargeError) as error:
                    submit_recharge(self.owner, tx_id=self.txid, expected_address=self.address)
                self.assertEqual(error.exception.code, "address_unavailable")
                self.assertFalse(ShopAccount.objects.exists())
                self.assertFalse(ShopRechargeRequest.objects.exists())

    @override_settings(TRON_REDIS_URL="redis://example.test/0")
    @patch.dict("os.environ", ENABLE_TRON_NETWORK="1")
    def test_scan_command_keeps_typed_incoming_receipts_without_address_subscription(self):
        trx = {**native_transfer(), "txID": self.txid.upper()}
        usdt = {**usdt_transfer(), "txID": "b1" * 32}
        outgoing = {**native_transfer(SENDER_HEX), "txID": "c2" * 32}
        outgoing["raw_data"]["contract"][0]["parameter"]["value"]["owner_address"] = RECIPIENT_HEX
        self_transfer = {**native_transfer(), "txID": "d3" * 32}
        self_transfer["raw_data"]["contract"][0]["parameter"]["value"]["owner_address"] = RECIPIENT_HEX
        provider = FakeTransferBlockProvider(trx, None)
        provider.block["transactions"] = [trx, usdt, outgoing, self_transfer]

        store = MemoryTronStore()
        command = "botcore.management.commands.scan_tron_blocks"
        with (
            patch(f"{command}.configure_tron_provider", return_value=(provider, None)),
            patch(f"{command}.get_tron_store", return_value=store),
        ):
            call_command("scan_tron_blocks", "--once", stdout=StringIO())
            self.assertEqual(store.get("cursor", "mainnet")["next_block"], 101)
            store.atomic(lambda txn: txn.put("cursor", "mainnet", {"next_block": 100, "last_scanned_block": 99}))
            call_command("scan_tron_blocks", "--once", stdout=StringIO())

        self.assertFalse(TronAddress.objects.exists())
        self.assertFalse(TronTransferEvent.objects.exists())
        self.assertEqual(store.records("notifications"), [])
        self.assertCountEqual([
            (row["currency"], row["to_address"], row["amount_sun"]) for row in store.records("events")
        ], [
            ("TRX", self.address, 1_000_000), ("USDT", self.address, 1_000_000),
        ])
        request = submit_recharge(self.owner, tx_id=usdt["txID"])
        self.assertEqual(shop_summary(self.owner).usdt_balance_sun, 0)
        with patch("botcore.commerce.recharges.get_tron_store", return_value=store):
            approved = confirm_recharge(request.pk, event_index=0, reviewed_by=self.admin, verified=True)
        self.assertEqual(approved.currency, "USDT")
        self.assertEqual(approved.redis_event_index, 0)
        self.assertIsNone(approved.event_id)
        self.assertEqual(shop_summary(self.owner).usdt_balance_sun, 1_000_000)

    def test_scanner_observation_requires_review_and_only_credits_one_claim(self):
        first = submit_recharge(self.owner, tx_id=self.txid.upper())
        duplicate = submit_recharge(self.owner, tx_id=self.txid)
        other = submit_recharge(self.other_owner, tx_id=self.txid)
        self.assertEqual(first.pk, duplicate.pk)
        self.assertEqual(list(list_recharges(self.other_owner)), [other])
        self.assertEqual(list(list_recharges(ShopOwner(self.bot.pk, 102, 201))), [])
        with self.assertRaisesRegex(RechargeError, "扫块事件"):
            confirm_recharge(first.pk, event_index=0, reviewed_by=self.admin, verified=True)

        event = self.observe_transfer()
        self.assertEqual(shop_summary(self.owner).trx_balance_sun, 0)
        with self.assertRaisesRegex(RechargeError, "实际到账"):
            confirm_recharge(first.pk, event_index=0, reviewed_by=self.admin, verified=False)

        ordinary_staff = get_user_model().objects.create_user(username="staff", is_staff=True)
        with self.assertRaisesRegex(RechargeError, "超级管理员"):
            confirm_recharge(first.pk, event_index=0, reviewed_by=ordinary_staff, verified=True)

        credit = confirm_recharge(first.pk, event_index=0, reviewed_by=self.admin, verified=True)
        replay = confirm_recharge(first.pk, event_index=0, reviewed_by=self.admin, verified=True)
        self.assertEqual(credit.reviewed_at, replay.reviewed_at)
        self.assertEqual(credit.event_id, event.pk)
        self.assertEqual(credit.reviewed_by_id, self.admin.pk)
        self.assertEqual(credit.status, ShopRechargeRequest.Status.CREDITED)
        with self.assertRaisesRegex(RechargeError, "已用于入账"):
            confirm_recharge(other.pk, event_index=0, reviewed_by=self.admin, verified=True)
        self.assertEqual(shop_summary(self.owner).trx_balance_sun, 1_000_000)
        self.assertEqual(shop_summary(self.other_owner).trx_balance_sun, 0)
        self.assertEqual(ShopLedgerEntry.objects.count(), 1)

    def test_wrong_receiving_address_or_nonstandard_usdt_has_no_effect(self):
        request = submit_recharge(self.owner, tx_id=self.txid)
        event = self.observe_transfer()
        TronTransferEvent.objects.filter(pk=event.pk).update(to_address=hex_to_address(SENDER_HEX))
        with self.assertRaisesRegex(RechargeError, "无法匹配"):
            confirm_recharge(request.pk, event_index=0, reviewed_by=self.admin, verified=True)
        TronTransferEvent.objects.filter(pk=event.pk).update(
            to_address=self.address, currency="USDT", contract_address=hex_to_address(SENDER_HEX),
        )
        with self.assertRaisesRegex(RechargeError, "无法匹配"):
            confirm_recharge(request.pk, event_index=0, reviewed_by=self.admin, verified=True)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_shop_history_protects_delete_and_confirm_write_rolls_back_balance(self):
        request = submit_recharge(self.owner, tx_id=self.txid)
        self.observe_transfer()
        ShopReceivingAddress.objects.filter(pk=self.receiving.pk).update(enabled=False)
        with patch.object(ShopRechargeRequest, "save", side_effect=RuntimeError("failed to save review")):
            with self.assertRaisesRegex(RuntimeError, "failed to save review"):
                confirm_recharge(request.pk, event_index=0, reviewed_by=self.admin, verified=True)
        request.refresh_from_db()
        self.assertEqual(request.status, ShopRechargeRequest.Status.PENDING)
        self.assertEqual(shop_summary(self.owner).trx_balance_sun, 0)
        self.assertFalse(ShopLedgerEntry.objects.exists())
        with self.assertRaisesRegex(RechargeError, "尚未开放"):
            submit_recharge(self.owner, tx_id="b1" * 32)
        confirm_recharge(request.pk, event_index=0, reviewed_by=self.admin, verified=True)
        response = APIClient().delete(f"/api/bots/{self.bot.pk}/")
        self.assertEqual(response.status_code, 409)
        self.assertTrue(TelegramBot.objects.filter(pk=self.bot.pk).exists())
        self.assertEqual(shop_summary(self.owner).trx_balance_sun, 1_000_000)

    @override_settings(TRON_REDIS_URL="redis://example.test/0")
    def test_disabled_shop_address_keeps_only_its_pending_exact_receipt(self):
        request = submit_recharge(self.owner, tx_id=self.txid)
        ShopReceivingAddress.objects.filter(pk=self.receiving.pk).update(enabled=False)
        with self.assertRaisesRegex(RechargeError, "尚未开放"):
            submit_recharge(self.owner, tx_id="b1" * 32)
        self.assertEqual(submit_recharge(self.owner, tx_id=self.txid).pk, request.pk)

        transfer = {**native_transfer(), "txID": self.txid.upper()}
        wrong_id = {**native_transfer(), "txID": "b1" * 32}
        wrong_address = {**native_transfer("41" + "00" * 19 + "02"), "txID": self.txid.upper()}
        transfer["raw_data"]["contract"] += wrong_address["raw_data"]["contract"]
        provider = FakeTransferBlockProvider(transfer, None)
        provider.block["transactions"].append(wrong_id)
        store = MemoryTronStore()
        load_scan_cursor(store, 80)
        with patch.object(store, "_commit", side_effect=RuntimeError("block save failed")):
            with self.assertRaisesRegex(RuntimeError, "block save failed"):
                scan_blocks(provider, confirmations=20, batch_size=1, store=store)
        self.assertEqual(store.records("events"), [])
        self.assertEqual(store.get("cursor", "mainnet")["next_block"], 80)
        scan_blocks(provider, confirmations=20, batch_size=1, store=store)
        event, = store.records("events")
        self.assertEqual(event["event_index"], 0)
        self.assertEqual(event["to_address"], self.address)
        with patch("botcore.commerce.recharges.get_tron_store", return_value=store):
            credited = confirm_recharge(request.pk, event_index=0, reviewed_by=self.admin, verified=True)
        self.assertEqual(credited.redis_event_index, 0)

    def test_legacy_credit_cannot_be_replayed_from_redis(self):
        first = submit_recharge(self.owner, tx_id=self.txid)
        other = submit_recharge(self.other_owner, tx_id=self.txid)
        event = self.observe_transfer()
        confirm_recharge(first.pk, event_index=0, reviewed_by=self.admin, verified=True)
        store = MemoryTronStore()

        def observe(txn):
            txn.put("events", 19, {
                "tx_id": event.tx_id, "event_index": 0, "block_number": 80,
                "currency": "TRX", "contract_address": "", "from_address": event.from_address,
                "to_address": event.to_address, "amount_sun": 1_000_000,
            })
            txn.put("events_by_tx", self.txid, {"event_ids": [19]})

        store.atomic(observe)
        with (
            override_settings(TRON_REDIS_URL="redis://example.test/0"),
            patch("botcore.commerce.recharges.get_tron_store", return_value=store),
        ):
            with self.assertRaisesRegex(RechargeError, "已用于入账"):
                confirm_recharge(other.pk, event_index=0, reviewed_by=self.admin, verified=True)
        self.assertEqual(ShopLedgerEntry.objects.count(), 1)

    def test_rejected_request_is_idempotent_and_cannot_be_credited(self):
        request = submit_recharge(self.owner, tx_id=self.txid)
        rejected = reject_recharge(request.pk, reviewed_by=self.admin)
        replay = reject_recharge(request.pk, reviewed_by=self.admin)
        self.assertEqual(rejected.status, ShopRechargeRequest.Status.REJECTED)
        self.assertEqual(rejected.reviewed_at, replay.reviewed_at)
        self.observe_transfer()
        with self.assertRaisesRegex(RechargeError, "已结束审核"):
            confirm_recharge(request.pk, event_index=0, reviewed_by=self.admin, verified=True)
        self.assertFalse(ShopLedgerEntry.objects.exists())


class RechargeAddressConcurrencyTests(TransactionTestCase):
    def test_address_change_waits_until_claim_commits(self):
        bot = TelegramBot.objects.create(name="换址测试", telegram_id=101)
        user = TelegramUser.objects.create(telegram_id=201)
        owner = ShopOwner(bot.pk, bot.telegram_id, user.telegram_id)
        original, replacement = hex_to_address(RECIPIENT_HEX), hex_to_address(SENDER_HEX)
        receiving = ShopReceivingAddress.objects.create(bot=bot, telegram_bot_id=101, address=original)

        def replace_address():
            try:
                with connection.cursor() as cursor:
                    if connection.vendor == "mysql":
                        cursor.execute("SET SESSION innodb_lock_wait_timeout = 1")
                    else:
                        cursor.execute("PRAGMA busy_timeout = 100")
                return ShopReceivingAddress.objects.filter(pk=receiving.pk).update(address=replacement)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                claim = submit_recharge(owner, tx_id="a0" * 32, expected_address=original)
                # 申请未提交前，另一连接不能改写刚核对过的收款配置。
                with self.assertRaises(OperationalError) as error:
                    pool.submit(replace_address).result(timeout=5)
                if connection.vendor == "mysql":
                    self.assertEqual(error.exception.args[0], 1205)
                else:
                    self.assertIn("locked", str(error.exception))
            self.assertEqual(pool.submit(replace_address).result(timeout=5), 1)
        claim.refresh_from_db()
        self.assertEqual(claim.receiving_address, original)
        self.assertEqual(get_receiving_address(owner), replacement)
