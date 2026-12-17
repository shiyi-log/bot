"""用假回执、内存 Redis 和假传输核对冻结提案、执行结果与投递时效。"""

from datetime import timedelta
from unittest.mock import Mock, patch

from django.test import TestCase

from botcore.bot.bark_monitoring import deliver_monitor_batch
from botcore.bot.transport import TelegramBotIdentity
from botcore.bot.tron_notification_delivery import TronNotificationDelivery
from botcore.crypto import encrypt_text
from botcore.models import BarkBinding, TelegramBot, TelegramUser, TronAddress, TronSubscription
from botcore.private_notices.models import NoticePreference
from botcore.services.bark import BarkError
from botcore.tests.test_tron_usdt_freeze import (
    CONFIRM, CONFIRMED, EXECUTED, FROZEN, OTHER, SUBMITTED, TARGET, TIME, TX_ID, alerts, receipt, submit,
)
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address
from botcore.tron.notification_events import build_chain_notifications, notification_subscriptions, queue_notifications


class FreezeDeliveryTests(TestCase):
    def setUp(self):
        self.now = TIME
        self.enterContext(patch("django.utils.timezone.now", side_effect=lambda: self.now))
        self.store = MemoryTronStore()
        self.bot = TelegramBot.objects.create(
            name="测试", enabled=True, telegram_id=101, token_ciphertext=encrypt_text("101:offline"),
        )
        self.address = TronAddress.objects.create(address=hex_to_address(TARGET), label="后台标签")
        self.owner = TelegramUser.objects.create(telegram_id=201)
        self.since = self.now - timedelta(minutes=1)
        self.subscription = TronSubscription.objects.create(
            bot=self.bot, telegram_bot_id=101, address=self.address, user=self.owner,
            transfer_started_at=self.since, remark="私人备注",
        )
        BarkBinding.objects.create(
            bot=self.bot, telegram_bot_id=101, user=self.owner, device_key="fake-device", enabled_since=self.since,
        )
        self.transport = Mock()
        self.transport.get_me.return_value = TelegramBotIdentity(101, "测试", None)
        self.emit = Mock()
        self.delivery = TronNotificationDelivery(lambda _: self.transport, store=self.store, emit=self.emit)
        self.send = Mock()

    def queue(self, *, executed=False):
        if executed:
            alert, = alerts(CONFIRM, receipt(CONFIRMED, FROZEN, EXECUTED))
            alert["tx_id"] = "CD" * 32
            alert["current_value"]["submission_tx_id"] = TX_ID
        else:
            alert, = alerts(submit(), receipt(SUBMITTED, CONFIRMED))
        alert.update(address=self.address.pk, block_timestamp=self.now)
        subscriptions = list(notification_subscriptions())

        def save(txn):
            pk = txn.next_id("alerts")
            txn.put("alerts", pk, {**alert, "id": pk, "block_timestamp": self.now.isoformat()})
            notices = build_chain_notifications(pk, alert, subscriptions)
            self.assertEqual(queue_notifications(txn, notices), 1)
            return pk

        return self.store.atomic(save)

    def telegram(self):
        return self.delivery.deliver_batch(stopping=lambda: False)

    def bark(self):
        with patch.dict("os.environ", ENABLE_BARK_NETWORK="1"):
            return deliver_monitor_batch(store=self.store, send=self.send, stopping=lambda: False)

    def update_alert(self, pk, **fields):
        self.store.atomic(lambda txn: txn.put("alerts", pk, {**txn.get("alerts", pk), **fields}))

    def test_transfer_only_proposal_resource_only_execution_links_and_private_remark(self):
        NoticePreference.objects.create(
            bot=self.bot, telegram_bot_id=101, owner_id=201, rules={"transfer": "off", "resource": "off"},
        )
        self.queue()
        TronSubscription.objects.update(remark="新备注💡")
        self.assertEqual(self.telegram()["sent"], 1)
        self.assertEqual(self.bark()["sent"], 1)
        self.now += timedelta(minutes=1)
        TronSubscription.objects.update(transfer_started_at=None, resource_started_at=self.since)
        self.queue(executed=True)
        self.assertEqual(self.telegram()["sent"], 1)
        self.assertEqual(self.bark()["sent"], 1)
        for index, (tx_id, title, stamp) in enumerate((
            (TX_ID, "USDT 冻结预警", "2023-11-15 06:13:20"),
            ("cd" * 32, "USDT 冻结已执行", "2023-11-15 06:14:20"),
        )):
            message = self.transport.send_message.call_args_list[index]
            user, text = message.args
            self.assertEqual(user, 201)
            self.assertIn("新备注💡", text)
            link = f"https://tronscan.org/#/transaction/{tx_id}"
            self.assertEqual(message.kwargs["reply_markup"]["inline_keyboard"][0][0]["url"], link)
            entity, = message.kwargs["entities"]
            start = 2 * entity["offset"]
            address = text.encode("utf-16-le")[start:start + 2 * entity["length"]].decode("utf-16-le")
            self.assertEqual((entity["type"], address), ("code", self.address.address))
            push = self.send.call_args_list[index].kwargs
            self.assertIn(link, push["body"])
            self.assertNotIn("备注", push["body"])
            for body in (text, push["title"] + push["body"]):
                for field in (title, f"#{2**256 - 1}", self.address.address, stamp):
                    self.assertIn(field, body)
                self.assertNotIn("后台标签", body)
                if index == 0:
                    self.assertIn("提交时尚未确认执行", body)
                    self.assertIn("可能不执行", body)
                else:
                    self.assertIn("该笔交易", body)
                    self.assertNotIn(TX_ID, body)
            self.assertEqual(self.emit.call_args_list[index].kwargs["notice_event"], title)
        for private in ("备注", self.address.address, TX_ID):
            self.assertNotIn(private, str(self.emit.call_args_list))
        self.assertNotIn("备注", str(self.store.records("notifications")))
        self.assertEqual(self.telegram()["sent"] + self.bark()["sent"], 0)

    def test_resolution_during_identity_lookup_cancels_before_reservation(self):
        pk = self.queue()

        def resolve():
            self.update_alert(pk, resolved_by_tx_id="cd" * 32)
            return TelegramBotIdentity(101, "测试", None)

        self.transport.get_me.side_effect = resolve
        self.assertEqual(self.telegram()["cancelled"], 1)
        self.assertEqual(self.store.get("notifications", 1)["attempts"], 0)
        self.assertEqual(self.bark()["cancelled"], 1)
        self.transport.send_message.assert_not_called()
        self.send.assert_not_called()

    def test_resolution_between_attempts_cancels_only_proposal_and_sends_execution(self):
        pk = self.queue()
        self.transport.send_message.side_effect = [TimeoutError(), None]
        self.send.side_effect = [BarkError("timeout", retryable=True), None]
        self.assertEqual(self.telegram()["retried"], 1)
        self.assertEqual(self.bark()["retried"], 1)
        self.now += timedelta(minutes=1)
        self.update_alert(pk, resolved_by_tx_id="cd" * 32)
        self.queue(executed=True)
        for deliver in (self.telegram, self.bark):
            stats = deliver()
            self.assertEqual((stats["cancelled"], stats["sent"]), (1, 1))
        self.assertEqual(self.store.get("notifications", 1)["attempts"], 1)
        self.assertIn("冻结已执行", self.transport.send_message.call_args.args[1])
        self.assertIn("冻结已执行", self.send.call_args.kwargs["title"])
        self.assertEqual(self.store.records("bark_notifications"), [])

    def test_no_stored_text_fallback_for_missing_or_mismatched_sources(self):
        other = hex_to_address(OTHER)
        missing = self.queue()
        self.store.atomic(lambda txn: txn.delete("alerts", missing))
        for executed in (False, True):
            for invalid in (
                {"id": 999}, {"address": 999}, {"address_value": other},
                {"tx_id": "bad"}, {"block_timestamp": ""}, {"alert_type": "resource_changed"},
            ):
                self.update_alert(self.queue(executed=executed), **invalid)
            for invalid in ({"target_address": other}, {"proposal_id": str(2**256)}, {"contract_address": other}):
                pk = self.queue(executed=executed)
                state = self.store.get("alerts", pk)["current_value"]
                self.update_alert(pk, current_value={**state, **invalid})
        count = len(self.store.records("notifications"))
        self.assertEqual(self.telegram()["cancelled"], count)
        self.assertEqual(self.bark()["cancelled"], count)
        self.transport.send_message.assert_not_called()
        self.send.assert_not_called()

    def test_recheck_subscription_cutoffs_and_each_independent_switch(self):
        for changes, rules in (
            ({"transfer_started_at": None}, {}),
            ({"transfer_started_at": TIME, "resource_started_at": TIME + timedelta(seconds=1)}, {}),
            ({}, {"usdt_freeze": "off"}),
            ({}, {"usdt_freeze": TIME.isoformat()}),
        ):
            with self.subTest(changes=changes, rules=rules):
                TronSubscription.objects.update(transfer_started_at=self.since, resource_started_at=None)
                self.queue()
                self.queue(executed=True)
                if changes:
                    TronSubscription.objects.update(**changes)
                NoticePreference.objects.update_or_create(
                    bot=self.bot, telegram_bot_id=101, owner_id=201, defaults={"rules": rules},
                )
                self.assertEqual(self.telegram()["cancelled"], 2)
                self.assertEqual(self.bark()["cancelled"], 2)
        self.transport.send_message.assert_not_called()
        self.send.assert_not_called()
        self.now += timedelta(seconds=1)
        self.queue()
        TronSubscription.objects.update(resource_started_at=self.now)
        self.assertEqual(self.telegram()["sent"], 1)
        self.assertEqual(self.bark()["sent"], 1)

    def test_disabled_address_or_changed_bot_identity_cancels_both_channels(self):
        self.queue()
        TronAddress.objects.update(enabled=False)
        self.assertEqual(self.telegram()["cancelled"], 1)
        self.assertEqual(self.bark()["cancelled"], 1)
        TronAddress.objects.update(enabled=True)
        self.queue(executed=True)
        TelegramBot.objects.filter(pk=self.bot.pk).update(telegram_id=102)
        self.assertEqual(self.telegram()["cancelled"], 1)
        self.assertEqual(self.bark()["cancelled"], 1)
        self.transport.send_message.assert_not_called()
        self.send.assert_not_called()

    def test_paused_bot_defers_telegram_then_rechecks_proposal_on_resume(self):
        pk = self.queue()
        TelegramBot.objects.filter(pk=self.bot.pk).update(enabled=False)
        self.assertEqual(self.telegram()["deferred"], 1)
        self.assertEqual(self.bark()["cancelled"], 1)
        self.update_alert(pk, resolved_by_tx_id="cd" * 32)
        self.now += timedelta(seconds=3)
        TelegramBot.objects.filter(pk=self.bot.pk).update(enabled=True)
        self.assertEqual(self.telegram()["cancelled"], 1)
        self.transport.send_message.assert_not_called()
        self.send.assert_not_called()

    def test_account_pause_or_bark_rebinding_and_telegram_identity_mismatch(self):
        self.queue()
        TelegramUser.objects.filter(pk=self.owner.pk).update(is_active=False)
        self.assertEqual(self.telegram()["cancelled"], 1)
        self.assertEqual(self.bark()["cancelled"], 1)
        TelegramUser.objects.filter(pk=self.owner.pk).update(is_active=True)
        self.queue(executed=True)
        BarkBinding.objects.all().delete()
        BarkBinding.objects.create(
            bot=self.bot, telegram_bot_id=101, user=self.owner, device_key="other-device", enabled_since=self.since,
        )
        self.transport.get_me.return_value = TelegramBotIdentity(102, "其他机器人", None)
        self.assertEqual(self.telegram()["cancelled"], 1)
        self.assertEqual(self.bark()["cancelled"], 1)
        self.transport.send_message.assert_not_called()
        self.send.assert_not_called()
