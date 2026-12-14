from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from django.test import TestCase

from botcore.bot.transport import TelegramBotAPITransport, TelegramBotIdentity
from botcore.bot.tron_notification_delivery import TronNotificationDelivery
from botcore.crypto import encrypt_text
from botcore.models import TelegramBot, TelegramUser, TronAddress, TronSubscription
from botcore.tests.test_tron_block_transfers import OWNER, RECIPIENT, TOKEN, call, native, transaction, trigger
from botcore.tests.test_tron_chain_notifications import permission_update, trc10_transfer
from botcore.tests.test_tron_notification_events import MAINNET_USDT_HEX, FakeTransferBlockProvider
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.address_lookup import TELEGRAM_TEXT_LIMIT, telegram_text_length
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

    def assert_shared_details(self, message, tx_id=TX_ID):
        text = message.args[1]
        self.assertEqual(text.count("⏰"), 1)
        self.assertTrue(text.endswith("⏰变化时间：2026-12-13 16:00:00"))
        self.assertEqual(message.kwargs["reply_markup"]["inline_keyboard"], [[{
            "text": "查询交易详情", "url": "https://tronscan.org/#/transaction/" + tx_id.lower(),
        }]])

    def code_addresses(self, message):
        encoded = message.args[1].encode("utf-16-le")
        addresses = []
        for entity in message.kwargs["entities"]:
            self.assertEqual(entity["type"], "code")
            start, length = entity["offset"], entity["length"]
            self.assertLessEqual(2 * (start + length), len(encoded))
            addresses.append(encoded[2 * start:2 * (start + length)].decode("utf-16-le"))
        return addresses

    def test_single_transfer_shares_verified_balances_across_subscriptions_and_retries(self):
        self.subscribe(201, address=self.recipient)
        self.subscribe(202, address=self.recipient, resource_started_at=self.started)
        self.provider.block["transactions"] = [transaction(native(1_500_000), tx_id=TX_ID)]
        self.provider.get_transaction_balances = Mock(return_value={"USDT": 1_500_000, "TRX": 1_500_000})
        self.provider.get_transaction_availability = Mock()
        self.provider.get_transaction_receipt = Mock()
        with patch("botcore.tron.transaction_assets.monotonic", return_value=100):
            self.assertEqual(scan_blocks(self.provider, store=self.store)["notifications"], 2)
        self.provider.get_transaction_balances.assert_called_once_with(
            self.recipient.address, TX_ID.lower(), self.provider.height, deadline=108,
        )
        self.provider.get_transaction_availability.assert_not_called()
        self.provider.get_transaction_receipt.assert_not_called()
        self.transport.send_message.side_effect = [TimeoutError(), None, None]
        self.assertEqual(self.deliver()["retried"], 1)
        self.now += timedelta(minutes=1)
        self.provider.get_transaction_balances.return_value = {"TRX": 0}
        self.assertEqual(self.deliver()["sent"], 1)
        self.provider.get_transaction_balances.assert_called_once()
        first, second, retry = self.transport.send_message.call_args_list
        self.assertEqual(first, retry)
        self.assertEqual(first.args[1], second.args[1])
        self.assertEqual(first.args[1], (
            "🔔账户变化 → [ TRX 收入 ]\n\n"
            f"📪转账地址：\n{self.sender.address}\n\n"
            f"📪收款地址：\n{self.recipient.address}\n\n"
            "💵交易金额：1.50 TRX\n\n"
            "💵TRX可用余额：1.50 TRX\n\n"
            "💵USDT可用余额：1.50 USDT\n\n\n"
            "⏰交易时间：2026-12-13 16:00:00"
        ))
        self.assertEqual(self.code_addresses(first), [self.sender.address, self.recipient.address])
        self.assertEqual(first.kwargs["reply_markup"]["inline_keyboard"], [[{
            "text": "查询交易详情", "url": "https://tronscan.org/#/transaction/" + TX_ID.lower(),
        }]])

    def test_self_transfer_uses_one_lookup_and_keeps_zero_and_six_decimal_balances(self):
        self.subscribe(201, resource_started_at=self.started)
        transfer = native(1_000_000)
        transfer["parameter"]["value"]["to_address"] = OWNER
        self.provider.block["transactions"] = [transaction(transfer, tx_id=TX_ID)]
        self.provider.get_transaction_receipt = Mock()
        self.provider.get_transaction_balances = Mock(return_value={"TRX": 0, "USDT": 1})
        self.assertEqual(scan_blocks(self.provider, store=self.store)["notifications"], 1)
        self.provider.get_transaction_receipt.assert_not_called()
        self.provider.get_transaction_balances.assert_called_once()
        self.assertEqual(self.deliver()["sent"], 1)
        text = self.transport.send_message.call_args.args[1]
        self.assertIn("[ TRX 自转账 ]", text)
        self.assertIn("💵TRX可用余额：0.00 TRX\n\n💵USDT可用余额：0.000001 USDT", text)

    def test_partial_or_failed_lookups_are_never_replaced_with_zero_or_other_transactions(self):
        self.subscribe(201)
        self.provider.block["transactions"] = [transaction(usdt(), tx_id=f"{i:064x}") for i in range(1, 5)]
        self.provider.get_transaction_balances = Mock(side_effect=[
            {"TRX": False, "USDT": 1_500_000}, TimeoutError(), {"TRX": 1, "USDT": -1},
        ])
        with patch("botcore.tron.transaction_assets.monotonic", side_effect=[100, 101, 102, 105, 108]):
            self.assertEqual(scan_blocks(self.provider, store=self.store)["notifications"], 4)
        self.assertEqual(self.provider.get_transaction_balances.call_count, 3)
        self.assertEqual(self.deliver()["sent"], 4)
        first, failed, third, expired = [m.args[1] for m in self.transport.send_message.call_args_list]
        self.assertIn("💵USDT可用余额：1.50 USDT\n\n\n⏰交易时间：", first)
        self.assertNotIn("TRX可用余额", first)
        self.assertIn("💵TRX可用余额：0.000001 TRX\n\n\n⏰交易时间：", third)
        self.assertNotIn("USDT可用余额", third)
        for text in (failed, expired):
            self.assertIn("💵交易金额：73.50 USDT\n\n⏰交易时间：", text)
            self.assertNotIn("可用", text)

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
        self.assert_shared_details(message)
        self.assertEqual(self.code_addresses(message), [self.sender.address, self.recipient.address])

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
        self.provider.get_transaction_balances = Mock(wraps=self.provider.get_transaction_availability)
        self.provider.get_transaction_availability = Mock(wraps=self.provider.get_transaction_availability)
        scan_blocks(self.provider, store=self.store)
        self.provider.get_transaction_balances.assert_called_once()
        self.assertEqual(self.provider.get_transaction_balances.call_args.args[0], self.recipient.address)
        self.provider.get_transaction_availability.assert_called_once()
        self.assertEqual(self.provider.get_transaction_availability.call_args.args[0], self.sender.address)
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
        self.assertNotIn("交易 TRX", messages[203])
        self.assertIn("💵TRX可用余额：10.00 TRX\n\n💵USDT可用余额：73.50 USDT", messages[203])
        self.assertIn("[ 资产支出 ]", messages[204])
        self.assertIn("💵交易 TRX：-10 TRX", messages[204])
        self.assertIn("⚡变动能量：-218238", messages[204])
        self.assertNotIn("带宽", messages[204])
        self.assertNotIn("USDT", messages[204])

    def test_pausing_resource_monitoring_before_delivery_keeps_eligible_transfers(self):
        emit = Mock()
        self.delivery = TronNotificationDelivery(lambda token: self.transport, store=self.store, emit=emit)
        subscription = self.subscribe(201, resource_started_at=self.started)
        single = self.subscribe(202, resource_started_at=self.started, usdt_threshold_sun=73_500_001)
        scan_blocks(self.provider, store=self.store)
        TronSubscription.objects.filter(pk__in=(subscription.pk, single.pk)).update(resource_started_at=None)
        self.assertEqual(self.deliver()["sent"], 2)
        self.assertCountEqual(
            [entry.kwargs["notice_event"] for entry in emit.call_args_list], ["资产支出（TRX、USDT）", "TRX 支出"],
        )
        messages = {m.args[0]: m.args[1] for m in self.transport.send_message.call_args_list}
        self.assertIn("[ TRX 支出 ]", messages[202])
        self.assertIn("💵交易金额：10.00 TRX", messages[202])
        self.assertIn("💵TRX可用余额：10.00 TRX\n\n💵USDT可用余额：73.50 USDT", messages[202])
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
        for event in self.store.records("events"):
            pk = event["id"]
            self.assertEqual(self.store.get("notification_index", f"{sub.pk}:transfer:{pk}"), {"id": notice["id"]})
        TronSubscription.objects.filter(pk=sub.pk).update(resource_started_at=None)
        self.assertEqual(self.deliver()["sent"], 1)
        self.assertIn("💵交易金额：13.000001 TRX", self.transport.send_message.call_args.args[1])

    def test_same_currency_without_resource_monitoring_is_summed_in_a_single_simple_notice(self):
        self.subscribe(201)
        self.provider.block["transactions"] = [transaction(native(10_000_000), native(3_000_001), tx_id=TX_ID)]
        self.assertEqual(scan_blocks(self.provider, store=self.store)["notifications"], 1)
        self.assertEqual(self.deliver()["sent"], 1)
        message = self.transport.send_message.call_args
        self.assertEqual(message.args[1].count("[ TRX 支出 ]"), 1)
        self.assertIn("💵交易金额：13.000001 TRX", message.args[1])
        self.assertIn("💵TRX可用余额：10.00 TRX\n\n💵USDT可用余额：73.50 USDT", message.args[1])
        self.assertEqual(self.code_addresses(message), [self.sender.address, self.recipient.address])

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

    def test_multiple_recipients_share_one_message_but_a_different_hash_stays_separate(self):
        self.subscribe(201)
        other = native(20_000_000)
        other["parameter"]["value"]["to_address"] = TOKEN
        self.provider.block["transactions"] = [
            transaction(native(10_000_000), tx_id=TX_ID),
            transaction(other, usdt(), tx_id="cd" * 32),
        ]
        self.assertEqual(scan_blocks(self.provider, store=self.store)["notifications"], 2)
        first, second = self.store.records("notifications")
        self.assertFalse(first.get("tx_parts"))
        child, = second["tx_parts"]
        self.assertEqual(child["kind"], "transfer")
        self.assertEqual(child["daily_totals"]["expense_sun"], 73_500_000)
        self.assertEqual(self.deliver()["sent"], 2)
        single, combined = self.transport.send_message.call_args_list
        self.assertIn("💵交易金额：10.00 TRX", single.args[1])
        self.assertNotIn("交易 USDT", single.args[1])
        self.assertIn("💵USDT可用余额：73.50 USDT", single.args[1])
        self.assert_shared_details(combined, "cd" * 32)
        self.assertIn("[ TRX 支出 ]", combined.args[1])
        self.assertIn("[ USDT 支出 ]", combined.args[1])
        self.assertIn("💵交易金额：20.00 TRX", combined.args[1])
        self.assertIn("💵交易金额：73.50 USDT", combined.args[1])
        self.assertNotIn("可用", combined.args[1])
        self.assertEqual(self.code_addresses(combined), [
            self.sender.address, hex_to_address(TOKEN), self.sender.address, self.recipient.address,
        ])

    def test_transfer_and_resource_parts_follow_their_own_subscription_at_delivery(self):
        emit = Mock()
        self.delivery = TronNotificationDelivery(lambda token: self.transport, store=self.store, emit=emit)
        full, transfers, resources, paused = [
            self.subscribe(user_id, resource_started_at=self.started) for user_id in (201, 202, 203, 204)
        ]
        self.provider.block["transactions"] = [transaction(
            native(10_000_000), trc10_transfer(amount=42), permission_update(),
            trigger(call("095ea7b3", 111)), trigger(call("095ea7b3", 0)), tx_id=TX_ID,
        )]
        self.assertEqual(scan_blocks(self.provider, store=self.store)["notifications"], 4)
        notices = {n["subscription_id"]: n for n in self.store.records("notifications")}
        self.assertEqual(len(notices[full.pk]["tx_parts"]), 4)
        TronSubscription.objects.filter(pk__in=(transfers.pk, paused.pk)).update(resource_started_at=None)
        TronSubscription.objects.filter(pk__in=(resources.pk, paused.pk)).update(transfer_started_at=None)
        stats = self.deliver()
        self.assertEqual((stats["sent"], stats["cancelled"]), (3, 1))
        labels = {entry.kwargs["notification_id"]: entry.kwargs["notice_event"] for entry in emit.call_args_list}
        self.assertEqual(len(labels), 3)
        self.assertEqual(labels[notices[transfers.pk]["id"]], "TRX 支出")
        self.assertNotIn("TRX", labels[notices[resources.pk]["id"]])
        for target in (full, resources):
            for title in ("TRC10 支出", "账户权限变动", "合约授权", "取消合约授权"):
                self.assertIn(title, labels[notices[target.pk]["id"]].split("、"))
        messages = {m.args[0]: m for m in self.transport.send_message.call_args_list}
        self.assertEqual(set(messages), {201, 202, 203})
        for chat_id in (201, 203):
            message = messages[chat_id]
            self.assert_shared_details(message)
            for title in ("TRC10 支出", "账户权限变动", "合约授权", "取消合约授权"):
                self.assertEqual(message.args[1].count(f"[ {title} ]"), 1)
            self.assertIn("💵转账数量（原始单位）：42", message.args[1])
            self.assertIn("所有者阈值：2", message.args[1])
            self.assertIn("💵授权额度（原始单位）：- 111", message.args[1])
        for chat_id in (201, 202):
            self.assertIn("[ TRX 支出 ]", messages[chat_id].args[1])
            self.assertIn("💵交易金额：10.00 TRX", messages[chat_id].args[1])
        self.assertNotIn("TRX", messages[203].args[1])
        self.assertEqual(messages[202].args[1].count("🔔"), 1)
        self.assertIn("💵TRX可用余额：10.00 TRX\n\n💵USDT可用余额：73.50 USDT", messages[202].args[1])
        self.assertNotIn("TRC10", messages[202].args[1])
        self.assertNotIn("授权", messages[202].args[1])
        self.assertNotIn("权限", messages[202].args[1])

    def test_missing_and_mismatched_sources_fall_back_to_active_parts_in_one_message(self):
        self.subscribe(201, resource_started_at=self.started, remark="合并备注")
        paused = self.subscribe(202, resource_started_at=self.started, remark="仅资源备注")
        self.provider.block["transactions"] = [transaction(
            native(10_000_000), permission_update(), tx_id=TX_ID,
        )]
        self.assertEqual(scan_blocks(self.provider, store=self.store)["notifications"], 2)
        TronSubscription.objects.filter(pk=paused.pk).update(transfer_started_at=None)

        def damage_sources(txn):
            txn.rows["events"].clear()
            txn.put("alerts", 1, {**txn.get("alerts", 1), "tx_id": "cd" * 32})

        self.store.atomic(damage_sources)
        self.assertEqual(self.deliver()["sent"], 2)
        self.assertEqual(self.deliver()["sent"], 0)
        messages = {m.args[0]: m for m in self.transport.send_message.call_args_list}
        self.assert_shared_details(messages[201])
        combined = messages[201].args[1]
        self.assertIn("TRON 转账提醒\n支出 10 TRX", combined)
        self.assertIn("TRON 账户权限变动提醒", combined)
        self.assertEqual(combined.count("地址备注：合并备注"), 1)
        self.assertNotIn("另有", combined)
        single = messages[202].args[1]
        self.assertIn("TRON 账户权限变动提醒", single)
        self.assertIn("仅资源备注", single)
        self.assertNotIn("TRX", single)
        for message in messages.values():
            self.assertNotIn("cd" * 32, message.args[1])

    def test_damaged_group_hash_cannot_restore_a_paused_transfer(self):
        sub = self.subscribe(201, resource_started_at=self.started)
        self.provider.block["transactions"] = [transaction(
            native(10_000_000), permission_update(), tx_id=TX_ID,
        )]
        self.assertEqual(scan_blocks(self.provider, store=self.store)["notifications"], 1)
        notice, = self.store.records("notifications")
        self.assertEqual(notice["kind"], "transfer")
        notice.pop("group_tx_id")
        self.store.atomic(lambda txn: txn.put("notifications", notice["id"], notice))
        TronSubscription.objects.filter(pk=sub.pk).update(transfer_started_at=None)
        self.assertEqual(self.deliver()["sent"], 1)
        self.transport.send_message.assert_called_once()
        self.assertEqual(self.transport.send_message.call_args.args[1], notice["tx_parts"][0]["text"])

    def test_long_transaction_keeps_whole_sections_and_one_button_in_one_message(self):
        self.subscribe(201)
        transfers = []
        for i in range(1, 51):
            transfer = native(i * 1_000_000)
            transfer["parameter"]["value"]["to_address"] = f"41{i:040x}"
            transfers.append(transfer)
        self.provider.block["transactions"] = [transaction(*transfers, tx_id=TX_ID)]
        self.assertEqual(scan_blocks(self.provider, store=self.store)["notifications"], 1)
        self.assertEqual(len(self.store.records("notification_index")), len(transfers))
        self.assertEqual(self.deliver()["sent"], 1)
        self.assertEqual(self.deliver()["sent"], 0)
        self.transport.send_message.assert_called_once()
        message = self.transport.send_message.call_args
        self.assert_shared_details(message)
        text = message.args[1]
        self.assertLessEqual(telegram_text_length(text), TELEGRAM_TEXT_LIMIT)
        shown = text.count("[ TRX 支出 ]")
        self.assertGreater(shown, 0)
        self.assertLess(shown, len(transfers))
        self.assertIn(f"另有 {len(transfers) - shown} 项变动", text)
        self.assertEqual(text.count("💵交易金额："), shown)
        self.assertEqual(self.code_addresses(message), [
            address for i in range(1, shown + 1) for address in (self.sender.address, hex_to_address(f"41{i:040x}"))
        ])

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
        for other, show_trc10 in ((trc10_transfer(recipient=TOKEN), True), (other_token, False)):
            with self.subTest(other=other["type"]):
                self.store = MemoryTronStore()
                self.delivery = TronNotificationDelivery(lambda token: self.transport, store=self.store)
                self.transport.send_message.reset_mock()
                block = AssetBlockProvider(transaction(native(10_000_000), other, tx_id=TX_ID), self.now)
                block.get_transaction_receipt = Mock(wraps=block.get_transaction_receipt)
                scan_blocks(block, store=self.store)
                self.assertEqual(self.deliver()["sent"], 1)
                message = self.transport.send_message.call_args
                text = message.args[1]
                self.assertIn("[ TRX 支出 ]", text)
                if show_trc10:
                    self.assert_shared_details(message)
                    self.assertIn("[ TRC10 支出 ]", text)
                    self.assertIn(hex_to_address(TOKEN), text)
                self.assertNotIn("变动能量", text)
                self.assertNotIn("变动带宽", text)
                block.get_transaction_receipt.assert_not_called()
