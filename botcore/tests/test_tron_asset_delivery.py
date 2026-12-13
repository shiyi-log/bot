from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from django.test import TestCase

from botcore.bot.transport import TelegramBotAPITransport, TelegramBotIdentity
from botcore.bot.tron_notification_delivery import TronNotificationDelivery
from botcore.crypto import encrypt_text
from botcore.models import TelegramBot, TelegramUser, TronAddress, TronSubscription
from botcore.tests.test_tron_block_transfers import OWNER, RECIPIENT, TOKEN, call, native, transaction, trigger
from botcore.tests.test_tron_chain_notifications import trc10_transfer
from botcore.tests.test_tron_notification_events import MAINNET_USDT_HEX, FakeTransferBlockProvider
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address
from botcore.tron.monitoring import apply_snapshot
from botcore.tron.providers import TronSnapshot
from botcore.tron.scanner import scan_blocks


TX_ID = "Ab" * 32


def usdt():
    return trigger(call("a9059cbb", 73_500_000), contract=MAINNET_USDT_HEX)


class AssetBlockProvider(FakeTransferBlockProvider):
    def get_transaction_receipt(self, tx_id, *, deadline):
        return {
            "id": tx_id, "blockNumber": self.height,
            "blockTimeStamp": self.block["block_header"]["raw_data"]["timestamp"],
            "receipt": {"energy_usage": 218238, "net_usage": 435, "result": "SUCCESS"},
        }

    def get_transaction_availability(self, address, tx_id, block_number, *, deadline):
        return {
            "TRX": 10_000_000, "USDT": 73_500_000,
            "energy_available": 938463163, "bandwidth_available": 7502017,
        }


class TronAssetDeliveryTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 13, 8, tzinfo=UTC)
        self.enterContext(patch("django.utils.timezone.now", side_effect=lambda: self.now))
        self.started = self.now - timedelta(minutes=1)
        self.store = MemoryTronStore()
        self.bot = TelegramBot.objects.create(
            name="测试机器人", enabled=True, telegram_id=101, token_ciphertext=encrypt_text("101:synthetic-token"),
        )
        self.sender = TronAddress.objects.create(address=hex_to_address(OWNER), admin_managed=False)
        self.recipient = TronAddress.objects.create(address=hex_to_address(RECIPIENT), admin_managed=False)
        self.provider = AssetBlockProvider(transaction(native(10_000_000), usdt(), tx_id=TX_ID), self.now)
        self.transport = Mock(spec=TelegramBotAPITransport)
        self.transport.get_me.return_value = TelegramBotIdentity(101, "测试机器人", None)
        self.delivery = TronNotificationDelivery(lambda token: self.transport, store=self.store)

    def subscribe(self, user_id, *, address=None, **fields):
        return TronSubscription.objects.create(
            bot=self.bot, telegram_bot_id=self.bot.telegram_id, address=address or self.sender,
            user=TelegramUser.objects.create(telegram_id=user_id), transfer_started_at=self.started, **fields,
        )

    def deliver(self):
        return self.delivery.deliver_batch(stopping=lambda: False)

    def test_four_assets_share_one_notice_and_retry_without_recounting_on_block_replay(self):
        self.subscribe(201, resource_started_at=self.started, energy_threshold=218238, bandwidth_threshold=435)
        self.assertEqual(scan_blocks(self.provider, store=self.store)["notifications"], 1)
        self.assertEqual(len(self.store.records("events")), 2)
        daily = self.store.records("transfer_daily")
        self.assertCountEqual([entry["totals"]["expense_sun"] for entry in daily], [10_000_000, 73_500_000])
        self.transport.send_message.side_effect = [TimeoutError(), None]
        self.assertEqual(self.deliver()["retried"], 1)
        message = self.transport.send_message.call_args
        self.assertEqual(message.args, (201, (
            "🔔账户变化 → [ 资产支出 ]\n\n"
            f"📪转账地址：\n{self.sender.address}\n\n"
            f"📪收款地址：\n{self.recipient.address}\n\n"
            "💵交易 TRX：-10 TRX\n\n💵可用 TRX：10 TRX\n\n"
            "💵交易 USDT：-73.50 USDT\n\n💵可用 USDT：73.50 USDT\n\n"
            "⚡变动能量：-218238\n\n⚡可用能量：938463163\n\n"
            "🌐变动带宽：-435\n\n🌐可用带宽：7502017\n\n"
            "⏰变化时间：2026-12-13 16:00:00"
        )))
        self.assertEqual(message.kwargs["reply_markup"]["inline_keyboard"], [[{
            "text": "查询交易详情", "url": "https://tronscan.org/#/transaction/" + TX_ID.lower(),
        }]])
        encoded = message.args[1].encode("utf-16-le")
        self.assertEqual([
            (e["type"], encoded[2 * e["offset"]:2 * (e["offset"] + e["length"])].decode("utf-16-le"))
            for e in message.kwargs["entities"]
        ], [("code", self.sender.address), ("code", self.recipient.address)])

        self.store.atomic(lambda txn: txn.put("cursor", "mainnet", {"next_block": 100, "last_scanned_block": 99}))
        self.provider.block["transactions"][0]["txID"] = TX_ID.lower()
        self.assertEqual(scan_blocks(self.provider, store=self.store)["notifications"], 0)
        self.assertEqual(self.store.records("transfer_daily"), daily)
        self.now += timedelta(minutes=1)
        self.assertEqual(self.deliver()["sent"], 1)
        self.assertEqual(self.transport.send_message.call_args_list, [message, message])
        self.assertEqual(self.deliver()["sent"], 0)

    def test_direction_and_thresholds_are_applied_per_user_before_merging(self):
        self.subscribe(201, incoming_only=True, resource_started_at=self.started)
        self.subscribe(202, address=self.recipient, incoming_only=True, resource_started_at=self.started)
        self.subscribe(203, trx_threshold_sun=10_000_001, usdt_threshold_sun=73_500_000)
        self.subscribe(204, resource_started_at=self.started, usdt_threshold_sun=73_500_001, bandwidth_threshold=436)
        self.subscribe(
            205, resource_started_at=self.started, trx_threshold_sun=10_000_001, usdt_threshold_sun=73_500_001,
        )
        scan_blocks(self.provider, store=self.store)
        self.assertEqual(self.deliver()["sent"], 3)
        messages = {m.args[0]: m.args[1] for m in self.transport.send_message.call_args_list}
        self.assertEqual(set(messages), {202, 203, 204})
        self.assertIn("[ 资产收入 ]", messages[202])
        self.assertIn("💵交易 TRX：+10 TRX", messages[202])
        self.assertIn("💵交易 USDT：+73.50 USDT", messages[202])
        self.assertNotIn("能量", messages[202])
        self.assertNotIn("带宽", messages[202])
        self.assertIn("[ USDT 支出 ]", messages[203])
        self.assertIn("💵交易金额：73.50 USDT", messages[203])
        self.assertNotIn("TRX", messages[203])
        self.assertIn("[ 资产支出 ]", messages[204])
        self.assertIn("💵交易 TRX：-10 TRX", messages[204])
        self.assertIn("⚡变动能量：-218238", messages[204])
        self.assertNotIn("带宽", messages[204])
        self.assertNotIn("USDT", messages[204])

    def test_pausing_resource_monitoring_before_delivery_keeps_eligible_transfers(self):
        subscription = self.subscribe(201, resource_started_at=self.started)
        single = self.subscribe(202, resource_started_at=self.started, usdt_threshold_sun=73_500_001)
        scan_blocks(self.provider, store=self.store)
        TronSubscription.objects.filter(pk__in=(subscription.pk, single.pk)).update(resource_started_at=None)
        self.assertEqual(self.deliver()["sent"], 2)
        messages = {m.args[0]: m.args[1] for m in self.transport.send_message.call_args_list}
        self.assertIn("[ TRX 支出 ]", messages[202])
        self.assertIn("💵交易金额：10.00 TRX", messages[202])
        for text in messages.values():
            self.assertNotIn("能量", text)
            self.assertNotIn("带宽", text)
        text = messages[201]
        self.assertIn("💵交易 TRX：-10 TRX", text)
        self.assertIn("💵交易 USDT：-73.50 USDT", text)

    def test_same_currency_transfers_are_summed_when_resources_are_paused(self):
        sub = self.subscribe(201, resource_started_at=self.started)
        self.provider.block["transactions"] = [transaction(native(10_000_000), native(3_000_001), tx_id=TX_ID)]
        self.assertEqual(scan_blocks(self.provider, store=self.store)["notifications"], 1)
        notice, = self.store.records("notifications")
        for pk in notice["asset_event_ids"]:
            self.assertEqual(self.store.get("notification_index", f"{sub.pk}:transfer:{pk}"), {"id": notice["id"]})
        TronSubscription.objects.filter(pk=sub.pk).update(resource_started_at=None)
        self.assertEqual(self.deliver()["sent"], 1)
        self.assertIn("💵交易金额：13.000001 TRX", self.transport.send_message.call_args.args[1])

    def test_wrong_receipt_and_unavailable_balances_do_not_hide_transfers_or_invent_resource_usage(self):
        self.subscribe(201, resource_started_at=self.started)
        wrong = self.provider.get_transaction_receipt("ef" * 32, deadline=0)
        self.provider.get_transaction_receipt = Mock(return_value=wrong)
        self.provider.get_transaction_availability = Mock(side_effect=TimeoutError())
        scan_blocks(self.provider, store=self.store)
        self.assertEqual(self.deliver()["sent"], 1)
        text = self.transport.send_message.call_args.args[1]
        self.assertIn("💵交易 TRX：-10 TRX", text)
        self.assertIn("💵交易 USDT：-73.50 USDT", text)
        self.assertNotIn("可用 TRX：0", text)
        self.assertNotIn("可用 USDT：0", text)
        self.assertNotIn("能量", text)
        self.assertNotIn("带宽", text)

    def test_separate_transactions_and_different_recipients_keep_individual_notices(self):
        self.subscribe(201)
        other = native(20_000_000)
        other["parameter"]["value"]["to_address"] = TOKEN
        self.provider.block["transactions"] = [
            transaction(native(10_000_000), tx_id=TX_ID),
            transaction(other, usdt(), tx_id="cd" * 32),
        ]
        scan_blocks(self.provider, store=self.store)
        self.assertEqual(self.deliver()["sent"], 3)
        messages = self.transport.send_message.call_args_list
        self.assertCountEqual([m.args[1].splitlines()[0] for m in messages], [
            "🔔账户变化 → [ TRX 支出 ]", "🔔账户变化 → [ TRX 支出 ]", "🔔账户变化 → [ USDT 支出 ]",
        ])
        other_message, = [m for m in messages if hex_to_address(TOKEN) in m.args[1]]
        self.assertIn("💵交易金额：20.00 TRX", other_message.args[1])

    def test_resource_sampling_stays_independent_even_at_the_same_time(self):
        self.subscribe(201, resource_started_at=self.started)
        for offset, energy in [(5, 300), (0, 250)]:
            apply_snapshot(
                self.sender, TronSnapshot(balance_sun=0, resource_state={"energy_available": energy}),
                checked_at=self.now - timedelta(seconds=offset), store=self.store,
            )
        scan_blocks(self.provider, store=self.store)
        self.assertEqual(self.deliver()["sent"], 2)
        sample, transfer = self.transport.send_message.call_args_list
        self.assertIn("⚡变动能量：-50\n\n⚡可用能量：250", sample.args[1])
        self.assertNotIn("USDT", sample.args[1])
        self.assertIn("⚡变动能量：-218238", transfer.args[1])
        self.assertIn("💵交易 USDT：-73.50 USDT", transfer.args[1])

    def test_other_contracts_prevent_attributing_all_transaction_usage_to_one_transfer(self):
        self.subscribe(201, resource_started_at=self.started)
        other_token = trigger("a9059cbb" + "0" * 24 + TOKEN[2:] + f"{7:064x}")
        for other, count in ((trc10_transfer(recipient=TOKEN), 2), (other_token, 1)):
            with self.subTest(other=other["type"]):
                self.store = MemoryTronStore()
                self.delivery = TronNotificationDelivery(lambda token: self.transport, store=self.store)
                self.transport.send_message.reset_mock()
                block = AssetBlockProvider(transaction(native(10_000_000), other, tx_id=TX_ID), self.now)
                block.get_transaction_receipt = Mock(wraps=block.get_transaction_receipt)
                scan_blocks(block, store=self.store)
                self.assertEqual(self.deliver()["sent"], count)
                messages = [item.args[1] for item in self.transport.send_message.call_args_list]
                self.assertTrue(any("[ TRX 支出 ]" in text for text in messages))
                self.assertFalse(any("变动能量" in text or "变动带宽" in text for text in messages))
                block.get_transaction_receipt.assert_not_called()
