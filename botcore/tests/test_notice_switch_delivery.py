"""从实际扫块和 Redis 投递入口验证个人通知项目，外部传输均使用替身。"""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from django.test import TestCase

from botcore.bot.transport import TelegramBotIdentity
from botcore.bot.tron_notification_delivery import TronNotificationDelivery
from botcore.crypto import encrypt_text
from botcore.models import TelegramBot, TelegramUser, TronAddress, TronSubscription
from botcore.private_notices.models import NoticePreference
from botcore.tests.test_tron_asset_delivery import TX_ID, AssetBlockProvider, usdt
from botcore.tests.test_tron_block_transfers import OWNER, call, native, transaction, trigger
from botcore.tests.test_tron_chain_notifications import permission_update, trc10_transfer
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address
from botcore.tron.monitoring import apply_snapshot
from botcore.tron.providers import TronSnapshot
from botcore.tron.scanner import scan_blocks


class NoticeSwitchDeliveryTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 14, 8, tzinfo=UTC)
        self.enterContext(patch("django.utils.timezone.now", side_effect=lambda: self.now))
        self.store = MemoryTronStore()
        self.bot = TelegramBot.objects.create(
            name="测试", enabled=True, telegram_id=101, token_ciphertext=encrypt_text("101:offline"),
        )
        self.address = TronAddress.objects.create(address=hex_to_address(OWNER))
        self.transport = Mock()
        self.transport.get_me.return_value = TelegramBotIdentity(101, "测试", None)
        self.emit = Mock()
        self.delivery = TronNotificationDelivery(lambda _: self.transport, store=self.store, emit=self.emit)

    def subscribe(self, owner):
        started = self.now - timedelta(minutes=2)
        return TronSubscription.objects.create(
            bot=self.bot, telegram_bot_id=101, address=self.address,
            user=TelegramUser.objects.create(telegram_id=owner),
            transfer_started_at=started, resource_started_at=started,
        )

    def rules(self, owner, **settings):
        NoticePreference.objects.update_or_create(
            bot=self.bot, telegram_bot_id=101, owner_id=owner, defaults={"rules": settings},
        )

    def scan(self, *contracts, tx_id=TX_ID, height=100):
        provider = AssetBlockProvider(transaction(*contracts, tx_id=tx_id), self.now, height=height)
        scan_blocks(provider, store=self.store)

    def deliver(self):
        return self.delivery.deliver_batch(stopping=lambda: False)

    def test_mixed_transaction_filters_each_part_and_log_for_its_owner(self):
        owners = {self.subscribe(owner).pk: owner for owner in (201, 202, 203, 204)}
        self.scan(
            native(10_000_000), trc10_transfer(amount=42), permission_update(),
            trigger(call("095ea7b3", 111)), trigger(call("095ea7b3", 0)),
        )
        before = self.store.records("notification_index")
        self.rules(201, transfer="off", trc10="off", authorization="off")
        self.rules(202, permission="off", resource="off", transfer="off")
        self.rules(203, transfer="off", trc10="off", permission="off", authorization="off")
        stats = self.deliver()
        self.assertEqual((stats["sent"], stats["cancelled"]), (3, 1))
        messages = {m.args[0]: m.args[1] for m in self.transport.send_message.call_args_list}
        notices = {n["id"]: owners[n["subscription_id"]] for n in self.store.records("notifications")}
        logs = {
            notices[m.kwargs["notification_id"]]: m.kwargs["notice_event"]
            for m in self.emit.call_args_list
        }
        for result in (messages, logs):
            self.assertEqual(set(result), {201, 202, 204})
            for title in ("TRX 支出", "TRC10 支出", "账户权限变动", "合约授权", "取消合约授权"):
                self.assertIn(title, result[204])
                self.assertEqual(title in result[201], title == "账户权限变动")
                self.assertEqual(title in result[202], title not in {"TRX 支出", "账户权限变动"})
        self.assertEqual(self.store.records("notification_index"), before)
        self.assertEqual(self.deliver()["sent"], 0)

    def test_resource_switch_filters_samples_and_embedded_usage_without_hiding_amounts(self):
        self.subscribe(201)
        self.subscribe(202)
        for offset, energy in ((5, 300), (0, 250)):
            apply_snapshot(
                self.address, TronSnapshot(balance_sun=0, resource_state={"energy_available": energy}),
                checked_at=self.now - timedelta(seconds=offset), store=self.store,
            )
        self.scan(native(10_000_000), usdt())
        self.rules(201, resource="off")
        self.rules(202, transfer="off")
        stats = self.deliver()
        self.assertEqual((stats["sent"], stats["cancelled"]), (2, 2))
        messages = {m.args[0]: m.args[1] for m in self.transport.send_message.call_args_list}
        self.assertIn("交易 TRX", messages[201])
        self.assertIn("交易 USDT", messages[201])
        self.assertNotIn("能量", messages[201])
        self.assertNotIn("带宽", messages[201])
        self.assertIn("能量", messages[202])
        self.assertNotIn("TRX", messages[202])

    def test_change_during_identity_check_cancels_before_send(self):
        self.subscribe(201)
        self.scan(native(10_000_000))

        def disable():
            self.rules(201, transfer="off")
            return TelegramBotIdentity(101, "测试", None)

        self.transport.get_me.side_effect = disable
        self.assertEqual(self.deliver()["cancelled"], 1)
        self.transport.send_message.assert_not_called()
        self.assertEqual(self.store.get("notifications", 1)["attempts"], 0)

    def test_reenable_does_not_replay_a_pending_retry_but_accepts_a_new_event(self):
        self.subscribe(201)
        self.scan(permission_update())
        self.transport.send_message.side_effect = [TimeoutError(), None]
        self.assertEqual(self.deliver()["retried"], 1)
        self.rules(201, permission="off")
        self.now += timedelta(minutes=1)
        self.rules(201, permission=self.now.isoformat())
        self.assertEqual(self.deliver()["cancelled"], 1)
        self.now += timedelta(seconds=1)
        self.scan(permission_update(), tx_id="cd" * 32, height=101)
        self.assertEqual(self.deliver()["sent"], 1)
        self.assertEqual(self.transport.send_message.call_count, 2)

    def test_legacy_resource_and_damaged_group_never_restore_a_hidden_part(self):
        self.subscribe(201)
        self.scan(native(10_000_000), permission_update())
        notice, = self.store.records("notifications")
        notice.pop("group_tx_id")
        legacy = {**notice, "id": 2, "kind": "resource", "text": "旧资源变动", "tx_parts": []}

        def save(txn):
            txn.put("notifications", notice["id"], notice)
            txn.put("notifications", 2, legacy)

        self.store.atomic(save)
        self.rules(201, transfer="off", resource="off")
        stats = self.deliver()
        self.assertEqual((stats["sent"], stats["cancelled"]), (1, 1))
        self.transport.send_message.assert_called_once_with(201, notice["tx_parts"][0]["text"])
