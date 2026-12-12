from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from django.test import TestCase

from botcore.bot.transport import TelegramBotAPITransport, TelegramBotIdentity
from botcore.bot.tron_notification_delivery import TronNotificationDelivery
from botcore.crypto import encrypt_text
from botcore.models import TelegramBot, TelegramUser, TronAddress, TronSubscription
from botcore.tests.test_tron_block_transfers import OWNER, RECIPIENT, TOKEN, call, transaction, trigger
from botcore.tests.test_tron_chain_notifications import permission_update, trc10_transfer
from botcore.tests.test_tron_notification_events import MAINNET_USDT_HEX, FakeTransferBlockProvider
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address
from botcore.tron.monitoring import apply_snapshot
from botcore.tron.providers import TronSnapshot
from botcore.tron.scanner import scan_blocks


class TronChainNoticeDeliveryTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 13, 8, tzinfo=UTC)
        self.enterContext(patch("django.utils.timezone.now", side_effect=lambda: self.now))
        self.store = MemoryTronStore()
        self.bot = TelegramBot.objects.create(
            name="测试机器人", enabled=True, telegram_id=101, token_ciphertext=encrypt_text("101:synthetic-token"),
        )
        self.address = TronAddress.objects.create(
            address=hex_to_address(OWNER), admin_managed=False, label="后台专用标签",
        )
        self.started_at = self.now - timedelta(minutes=1)
        self.subscription = self.subscribe(201, resource_started_at=self.started_at, remark="个人💡备注")
        self.transport = Mock(spec=TelegramBotAPITransport)
        self.transport.get_me.return_value = TelegramBotIdentity(101, "测试机器人", None)
        self.delivery = TronNotificationDelivery(lambda token: self.transport, store=self.store)

    def subscribe(self, user_id, **fields):
        return TronSubscription.objects.create(
            bot=self.bot, telegram_bot_id=self.bot.telegram_id, address=self.address,
            user=TelegramUser.objects.create(telegram_id=user_id), **fields,
        )

    def scan(self, *contracts):
        transactions = [
            transaction(contract, tx_id=f"{index:02X}" * 32) for index, contract in enumerate(contracts, start=10)
        ]
        block = FakeTransferBlockProvider(transactions[0], self.now)
        block.block["transactions"].extend(transactions[1:])
        scan_blocks(block, store=self.store)

    def deliver(self):
        return self.delivery.deliver_batch(stopping=lambda: False)

    def test_resource_subscriber_receives_permission_approval_and_revocation_with_exact_amounts(self):
        self.subscribe(202, transfer_started_at=self.started_at)
        self.subscribe(203, resource_started_at=None)
        maximum = 2**256 - 1
        self.scan(
            permission_update(),
            trigger(call("095ea7b3", 1_000_001), contract=MAINNET_USDT_HEX),
            trigger(call("095ea7b3", maximum)),
            trigger(call("095ea7b3", 0)),
        )
        self.assertEqual(self.deliver()["sent"], 4)
        self.assertEqual(self.deliver()["sent"], 0)
        messages = self.transport.send_message.call_args_list
        titles = ["账户权限变动提醒", "合约授权提醒", "合约授权提醒", "取消合约授权提醒"]
        for index, (message, title) in enumerate(zip(messages, titles, strict=True), start=10):
            chat_id, text = message.args
            self.assertEqual(chat_id, 201)
            self.assertIn(title, text.splitlines()[0])
            self.assertIn("个人💡备注", text)
            self.assertNotIn(self.address.label, text)
            self.assertIn("reply_markup", message.kwargs)
            buttons = message.kwargs["reply_markup"]["inline_keyboard"]
            self.assertIn(
                "https://tronscan.org/#/transaction/" + f"{index:02x}" * 32,
                [button["url"] for row in buttons for button in row],
            )
            encoded = text.encode("utf-16-le")
            addresses = [
                encoded[2 * entity["offset"]:2 * (entity["offset"] + entity["length"])].decode("utf-16-le")
                for entity in message.kwargs["entities"] if entity["type"] == "code"
            ]
            self.assertIn(self.address.address, addresses)
            if title == "账户权限变动提醒":
                self.assertIn(hex_to_address(RECIPIENT), addresses)
        self.assertIn("所有者阈值：2", messages[0].args[1])
        self.assertNotIn("取消", messages[1].args[1].splitlines()[0])
        self.assertIn("1.000001 USDT", messages[1].args[1])
        self.assertNotIn("取消", messages[2].args[1].splitlines()[0])
        self.assertIn(f"授权额度（原始单位）：{maximum}", messages[2].args[1])
        self.assertIn(hex_to_address(TOKEN), messages[2].args[1])
        self.assertIn("授权额度（原始单位）：0", messages[3].args[1])
        self.assertIn(hex_to_address(RECIPIENT), messages[3].args[1])

    def test_resource_sample_and_chain_alert_reach_the_same_subscriber_in_one_batch(self):
        for offset, energy in [(10, 300), (5, 250)]:
            apply_snapshot(
                self.address, TronSnapshot(balance_sun=0, resource_state={"energy_available": energy}),
                checked_at=self.now - timedelta(seconds=offset), store=self.store,
            )
        self.scan(trigger(call("095ea7b3", 0)))
        self.assertEqual(self.deliver()["sent"], 2)
        sample, cancellation = self.transport.send_message.call_args_list
        self.assertEqual([sample.args[0], cancellation.args[0]], [201, 201])
        self.assertIn("可用能量：300 → 250（-50）", sample.args[1])
        self.assertIn("取消合约授权提醒", cancellation.args[1])
        self.assertNotIn("可用能量", cancellation.args[1])

    def test_resource_sample_keeps_triggered_metrics_per_subscriber_after_threshold_edits(self):
        bandwidth_only = self.subscribe(202, resource_started_at=self.started_at, energy_threshold=11)
        for offset, energy, bandwidth in [(10, 10, 0), (5, 0, 25)]:
            snapshot = TronSnapshot(
                balance_sun=0, resource_state={"energy_available": energy, "bandwidth_available": bandwidth},
            )
            apply_snapshot(self.address, snapshot, checked_at=self.now - timedelta(seconds=offset), store=self.store)
        TronSubscription.objects.filter(pk=bandwidth_only.pk).update(
            energy_threshold=1, bandwidth_threshold=100, remark="带宽观察",
        )
        self.assertEqual(self.deliver()["sent"], 2)
        messages = {call.args[0]: call.args[1] for call in self.transport.send_message.call_args_list}
        self.assertIn("🔄 资源变动提醒", messages[201])
        self.assertIn("可用能量：10 → 0（-10）", messages[201])
        self.assertIn("可用带宽：0 → 25（+25）", messages[201])
        self.assertIn("🟢 带宽增加提醒    +25", messages[202])
        self.assertIn("地址备注：带宽观察", messages[202])
        self.assertNotIn("可用能量", messages[202])
        self.assertNotIn("个人💡备注", messages[202])

    def test_trc10_delivers_direction_and_raw_asset_amount_to_resource_subscribers_only(self):
        self.subscribe(202, transfer_started_at=self.started_at)
        TronSubscription.objects.filter(pk=self.subscription.pk).update(
            incoming_only=True, trx_threshold_sun=10**12, usdt_threshold_sun=10**12,
        )
        recipient = TronAddress.objects.create(address=hex_to_address(RECIPIENT), admin_managed=False)
        TronSubscription.objects.create(
            bot=self.bot, telegram_bot_id=self.bot.telegram_id, address=recipient,
            user=TelegramUser.objects.create(telegram_id=203), resource_started_at=self.started_at,
        )
        self.scan(trc10_transfer(amount=123_456_789), trc10_transfer(amount=123_456_789, recipient=OWNER))

        self.assertEqual(self.deliver()["sent"], 3)
        messages = self.transport.send_message.call_args_list
        expected = [
            (201, "TRC10 支出提醒", "-123456789"),
            (203, "TRC10 收入提醒", "+123456789"),
            (201, "TRC10 自转账提醒", "123456789"),
        ]
        for chat_id, title, amount in expected:
            with self.subTest(title=title):
                matches = [sent for sent in messages if title in sent.args[1].splitlines()[0]]
                self.assertEqual(len(matches), 1)
                message = matches[0]
                self.assertEqual(message.args[0], chat_id)
                text = message.args[1]
                self.assertIn("代币 ID：1000088", text)
                self.assertIn(f"转账数量（原始单位）：{amount}\n", text)
                self.assertIn("reply_markup", message.kwargs)

    def test_pause_and_restart_cancel_pending_chain_alerts_even_with_transfers_enabled(self):
        both = self.subscribe(202, resource_started_at=self.started_at, transfer_started_at=self.started_at)
        self.scan(permission_update(), trigger(call("095ea7b3", 0)), trc10_transfer())
        TronSubscription.objects.filter(pk=self.subscription.pk).update(resource_started_at=None)
        TronSubscription.objects.filter(pk=both.pk).update(resource_started_at=self.now + timedelta(seconds=1))
        self.assertEqual(self.deliver()["cancelled"], 6)
        self.transport.get_me.assert_not_called()
        self.transport.send_message.assert_not_called()

    def test_invalid_alert_data_falls_back_to_saved_text_and_next_notice_retries(self):
        self.scan(permission_update(), trigger(call("095ea7b3", 10)), trigger(call("095ea7b3", 0)))
        first, second, _ = self.store.records("notifications")

        def corrupt(txn):
            alert = txn.get("alerts", first["source_id"])
            txn.put("alerts", first["source_id"], {**alert, "address_value": hex_to_address(RECIPIENT)})
            alert = txn.get("alerts", second["source_id"])
            alert["current_value"]["amount_raw"] = "invalid"
            txn.put("alerts", second["source_id"], alert)

        self.store.atomic(corrupt)
        self.transport.send_message.side_effect = [None, None, TimeoutError(), None]
        self.assertEqual(self.deliver()["retried"], 1)
        attempts = self.transport.send_message.call_args_list
        for notice, message in zip((first, second), attempts[:2], strict=True):
            self.assertEqual(message.args[1], notice["text"] + "\n地址备注：个人💡备注")
            self.assertEqual(message.kwargs, {})
        self.now += timedelta(minutes=1)
        TronSubscription.objects.filter(pk=self.subscription.pk).update(remark="最新备注")
        self.assertEqual(self.deliver()["sent"], 1)
        retry = self.transport.send_message.call_args
        self.assertIn("取消合约授权提醒", retry.args[1])
        self.assertIn("最新备注", retry.args[1])
        self.assertIn("reply_markup", retry.kwargs)
        self.assertEqual(retry.kwargs["reply_markup"], attempts[2].kwargs["reply_markup"])
