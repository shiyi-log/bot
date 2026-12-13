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
        titles = ["账户权限变动", "合约授权", "合约授权", "取消合约授权"]
        for index, (message, title) in enumerate(zip(messages, titles, strict=True), start=10):
            chat_id, text = message.args
            self.assertEqual(chat_id, 201)
            self.assertTrue(text.startswith(f"🔔账户变化 → [ {title} ]\n\n📪监听地址：\n{self.address.address}\n\n"))
            self.assertTrue(text.endswith("\n\n⏰交易时间：2026-12-13 16:00:00"))
            self.assertNotIn("备注", text)
            self.assertNotIn("余额", text)
            self.assertNotIn(self.address.label, text)
            self.assertIn("reply_markup", message.kwargs)
            buttons = message.kwargs["reply_markup"]["inline_keyboard"]
            self.assertEqual(buttons, [[{
                "text": "查询交易详情", "url": "https://tronscan.org/#/transaction/" + f"{index:02x}" * 32,
            }]])
            encoded = text.encode("utf-16-le")
            self.assertTrue(all(entity["type"] == "code" for entity in message.kwargs["entities"]))
            addresses = [
                encoded[2 * entity["offset"]:2 * (entity["offset"] + entity["length"])].decode("utf-16-le")
                for entity in message.kwargs["entities"]
            ]
            if title == "账户权限变动":
                self.assertEqual(addresses, [self.address.address, hex_to_address(RECIPIENT)])
                self.assertIn(f"\n{hex_to_address(RECIPIENT)}\n（权重 2）", text)
            else:
                contract = hex_to_address(MAINNET_USDT_HEX if index == 11 else TOKEN)
                self.assertEqual(addresses, [self.address.address, contract, hex_to_address(RECIPIENT)])
                self.assertIn(f"📪合约地址：\n{contract}\n\n📪被授权地址：\n{hex_to_address(RECIPIENT)}\n\n", text)
        self.assertIn("所有者阈值：2", messages[0].args[1])
        self.assertIn("1.000001 USDT", messages[1].args[1])
        self.assertIn(f"授权额度（原始单位）：{maximum}", messages[2].args[1])
        self.assertIn("授权额度（原始单位）：0", messages[3].args[1])

    def test_usdt_allowance_pads_whole_units_and_zero_without_rounding_small_amounts(self):
        self.scan(*(trigger(call("095ea7b3", amount), contract=MAINNET_USDT_HEX) for amount in (3_000_000, 1, 0)))
        self.assertEqual(self.deliver()["sent"], 3)
        messages = self.transport.send_message.call_args_list
        for message, amount in zip(messages, ("3.00", "0.000001", "0.00"), strict=True):
            self.assertIn(f"授权额度：{amount} USDT", message.args[1])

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
        self.assertIn("⚡变动能量：-50\n\n⚡可用能量：250", sample.args[1])
        self.assertIn("🔔账户变化 → [ 取消合约授权 ]", cancellation.args[1])
        self.assertNotIn("可用能量", cancellation.args[1])

    def test_energy_notice_uses_signed_delta_and_original_sample_time_after_later_changes(self):
        for offset, energy in [(15, 938681401), (10, 938463163), (5, 938463164)]:
            apply_snapshot(
                self.address, TronSnapshot(balance_sun=0, resource_state={"energy_available": energy}),
                checked_at=self.now - timedelta(seconds=offset), store=self.store,
            )
        self.now += timedelta(days=1)
        self.assertEqual(self.deliver()["sent"], 2)
        decrease, increase = self.transport.send_message.call_args_list
        self.assertEqual(decrease.args[1], (
            "🔔账户变化 → [ 能量 减少 ]\n\n"
            f"📪监听地址：\n\n{self.address.address}\n\n"
            "⚡变动能量：-218238\n\n"
            "⚡可用能量：938463163\n\n"
            "⏰变化时间：2026-12-13 15:59:50"
        ))
        self.assertEqual(increase.args[1], (
            "🔔账户变化 → [ 能量 增加 ]\n\n"
            f"📪监听地址：\n\n{self.address.address}\n\n"
            "⚡变动能量：+1\n\n"
            "⚡可用能量：938463164\n\n"
            "⏰变化时间：2026-12-13 15:59:55"
        ))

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
        self.assertEqual(messages[201], (
            "🔔账户变化 → [ 能量与带宽 变化 ]\n\n"
            f"📪监听地址：\n\n{self.address.address}\n\n"
            "⚡变动能量：-10\n\n"
            "⚡可用能量：0\n\n"
            "🌐可用带宽：0 → 25（+25）\n\n"
            "⏰变化时间：2026-12-13 15:59:55"
        ))
        self.assertEqual(messages[202], (
            "🔔账户变化 → [ 带宽 增加 ]\n\n"
            f"📪监听地址：\n{self.address.address}\n\n"
            "🌐可用带宽：0 → 25（+25）\n\n"
            "⏰上次采样：2026-12-13 15:59:50\n"
            "⏰本次采样：2026-12-13 15:59:55"
        ))
        self.assertNotIn("带宽观察", messages[202])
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
            (201, "TRC10 支出", recipient.address),
            (203, "TRC10 收入", recipient.address),
            (201, "TRC10 自转账", self.address.address),
        ]
        for chat_id, title, destination in expected:
            with self.subTest(title=title):
                matches = [sent for sent in messages if title in sent.args[1].splitlines()[0]]
                self.assertEqual(len(matches), 1)
                message = matches[0]
                self.assertEqual(message.args[0], chat_id)
                text = message.args[1]
                self.assertEqual(text, (
                    f"🔔账户变化 → [ {title} ]\n\n"
                    f"📪转账地址：\n{self.address.address}\n\n"
                    f"📪收款地址：\n{destination}\n\n"
                    "🪙代币 ID：1000088\n\n"
                    "💵转账数量（原始单位）：123456789\n\n"
                    "⏰交易时间：2026-12-13 16:00:00"
                ))
                self.assertEqual(message.kwargs["reply_markup"]["inline_keyboard"][0][0]["text"], "查询交易详情")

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
        self.assertIn("🔔账户变化 → [ 取消合约授权 ]", retry.args[1])
        self.assertNotIn("最新备注", retry.args[1])
        self.assertIn("reply_markup", retry.kwargs)
        self.assertEqual(retry, attempts[2])
