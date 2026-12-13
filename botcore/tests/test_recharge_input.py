"""从 Telegram 更新入口验证充值凭证输入、重试和审核回显。"""

from datetime import timedelta
from itertools import count
from unittest.mock import Mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from botcore.bot.transport import MAX_TELEGRAM_IDENTIFIER, TelegramTransport
from botcore.bot.updates import handle_update
from botcore.bot.wallet_menu import parse_wallet_callback, wallet_key
from botcore.commerce.models import ShopAccount, ShopLedgerEntry, ShopRechargeDraft
from botcore.commerce.recharges import (
    ShopReceivingAddress,
    ShopRechargeRequest,
    confirm_recharge,
    reject_recharge,
)
from botcore.models import (
    BotSupportSettings,
    PrivateSupportTask,
    TelegramBot,
    TelegramBotButton,
    TronSubscriptionDraft,
    TronTransferEvent,
)
from botcore.tron.addresses import hex_to_address


@override_settings(TRON_REDIS_URL="")
class RechargeInputTests(TestCase):
    tx_id = "a3" * 32
    address = hex_to_address("41" + "12" * 20)
    replacement = hex_to_address("41" + "34" * 20)

    def setUp(self):
        self.bot = TelegramBot.objects.create(name="测试商城", enabled=True, telegram_id=123, welcome_enabled=False)
        self.button = self.bot.buttons.create(module="recharge", text="充值")
        self.balance = self.bot.buttons.create(module="balance", text="余额明细", placement="keyboard")
        self.destination = ShopReceivingAddress.objects.create(bot=self.bot, telegram_bot_id=123, address=self.address)
        BotSupportSettings.objects.create(bot=self.bot, telegram_bot_id=123, admin_chat_ids=["51"])
        self.transport = Mock(spec=TelegramTransport, telegram_bot_id=123)
        self.ids = count(1)

    def send(self, text=None, *, data=None, user=42, **fields):
        identifier = next(self.ids)
        chat = {"type": "private", "id": user}
        if data:
            payload = {"callback_query": {
                "id": f"click-{identifier}", "from": {"id": user}, "data": data, "message": {"chat": chat},
            }}
        else:
            payload = {"message": {
                "from": {"id": user}, "chat": chat, "message_id": identifier, "text": text, **fields,
            }}
        return self.process({"update_id": identifier, **payload})

    def process(self, update):
        self.last_update = update
        self.result = handle_update(update, self.transport, self.bot)
        return self.transport.send_message.call_args.kwargs

    def key(self, menu, text):
        buttons = [key for row in menu["reply_markup"]["inline_keyboard"] for key in row]
        return next(key["callback_data"] for key in buttons if key["text"] == text)

    def open_input(self):
        guide = self.send(data=f"module:{self.button.pk}:recharge")
        return self.send(data=self.key(guide, "提交交易哈希"))

    def test_standalone_guide_submit_retry_review_and_statement(self):
        self.button.placement = "keyboard"
        self.button.position = 2
        self.button.save()
        guide = self.send("充值")
        self.assertEqual(guide, self.send("/shop_recharge"))
        self.assertIn("TRC20", guide["text"])
        entity, = guide["entities"]
        self.assertEqual(guide["text"][entity["offset"]:entity["offset"] + entity["length"]], self.address)
        self.assertFalse(ShopAccount.objects.exists())
        self.assertFalse(ShopRechargeDraft.objects.exists())
        prompt = self.send(data=self.key(guide, "提交交易哈希"))
        self.assertIn("10 分钟", prompt["text"])
        self.assertIn("/cancel", prompt["text"])
        for text, fields in (("错的哈希", {}), (self.address, {}), (self.tx_id, {"forward_origin": {"type": "user"}})):
            self.assertIn("64 位", self.send(text, **fields)["text"])
        self.assertFalse(PrivateSupportTask.objects.exists())
        self.assertFalse(ShopRechargeRequest.objects.exists())
        self.transport.send_message.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.send(self.tx_id.upper())
        self.transport.send_message.side_effect = None
        submission = self.last_update
        self.assertFalse(ShopRechargeDraft.objects.exists())
        record = ShopRechargeRequest.objects.get()
        self.assertEqual(record.tx_id, self.tx_id)
        self.assertEqual(record.receiving_address, self.address)
        self.assertFalse(ShopLedgerEntry.objects.exists())
        receipt = self.process(submission)
        self.assertIn("待审核", receipt["text"])
        self.assertEqual(self.send(self.tx_id), receipt)
        self.assertEqual(self.send(f"/shop_recharge {self.tx_id}"), receipt)
        self.assertEqual(ShopRechargeRequest.objects.count(), 1)
        self.assertFalse(PrivateSupportTask.objects.exists())
        TronTransferEvent.objects.create(
            tx_id=self.tx_id, event_index=0, block_number=10, currency="TRX", from_address=self.replacement,
            to_address=self.address, amount_sun=1_000_001,
        )
        reviewer = get_user_model().objects.create_superuser("reviewer")
        confirm_recharge(record.pk, event_index=0, verified=True, reviewed_by=reviewer)
        credited = self.send(data=self.key(receipt, "刷新进度"))
        self.assertIn("已入账：+1.000001 TRX", credited["text"])
        self.assertEqual(self.send(f"/shop_recharge {self.tx_id}"), credited)
        self.assertIn("+1.000001 TRX", self.send("余额明细")["text"])
        self.assertEqual(ShopLedgerEntry.objects.count(), 1)
        self.assertEqual(ShopAccount.objects.get().trx_balance_sun, 1_000_001)

    def test_address_change_before_prompt_and_before_submission(self):
        guide = self.send("/shop_recharge")
        old_key = self.key(guide, "提交交易哈希")
        self.open_input()
        ShopReceivingAddress.objects.update(address=self.replacement)
        self.assertIn("地址已变更", self.send(self.tx_id)["text"])
        self.assertIn(self.replacement, self.open_input()["text"])
        self.assertIn("地址已变更", self.send(data=old_key)["text"])
        self.assertFalse(ShopRechargeDraft.objects.exists())
        self.open_input()
        ShopReceivingAddress.objects.update(address=self.address)
        self.assertIn("地址已变更", self.send(f"/shop_recharge {self.tx_id}")["text"])
        self.assertFalse(ShopRechargeRequest.objects.exists())
        self.assertFalse(ShopAccount.objects.exists())

    def test_expiry_cancel_keyboard_switch_and_stale_source(self):
        self.open_input()
        self.assertIn("已取消", self.send("/cancel")["text"])
        self.assertFalse(ShopRechargeDraft.objects.exists())
        for switch in ("/start", "余额明细"):
            self.open_input()
            self.send(switch)
            self.assertFalse(ShopRechargeDraft.objects.exists())
        self.open_input()
        ShopRechargeDraft.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertIn("失效", self.send(self.tx_id)["text"])
        self.open_input()
        self.button.delete()
        self.assertIn("失效", self.send(self.tx_id)["text"])
        self.assertFalse(PrivateSupportTask.objects.exists())
        self.assertFalse(ShopRechargeRequest.objects.exists())

    def test_drafts_are_private_and_unrelated_chat_still_reaches_support(self):
        self.open_input()
        self.send(self.tx_id, user=43)
        self.assertEqual(PrivateSupportTask.objects.get().actor_chat_id, 43)
        self.transport.telegram_bot_id = 456
        self.send(self.tx_id)
        self.assertEqual(ShopRechargeDraft.objects.get().telegram_user_id, 42)
        self.transport.telegram_bot_id = 123
        ShopRechargeDraft.objects.update(expires_at=timezone.now() - timedelta(days=2))
        self.assertIn("转交客服", self.send("咨询商品")["text"])
        self.assertFalse(ShopRechargeDraft.objects.exists())
        self.assertFalse(ShopRechargeRequest.objects.exists())
        self.assertEqual(PrivateSupportTask.objects.count(), 2)

    def test_subscription_draft_and_recharge_input_replace_each_other(self):
        monitor = self.bot.buttons.create(module="tron_monitor", position=2, text="地址监控")
        action = f"module:{monitor.pk}:tron_monitor:transfer"
        self.send(data=action)
        self.assertTrue(TronSubscriptionDraft.objects.exists())
        self.open_input()
        self.assertFalse(TronSubscriptionDraft.objects.exists())
        self.send(data=action)
        self.assertFalse(ShopRechargeDraft.objects.exists())
        self.assertTrue(TronSubscriptionDraft.objects.exists())

    def test_rejection_is_final_and_pending_limit_hides_deposit_address(self):
        shop = self.bot.buttons.create(module="shop", text="商城", position=2)
        self.send(f"/shop_recharge {self.tx_id}")
        record = ShopRechargeRequest.objects.get()
        reviewer = get_user_model().objects.create_superuser("reviewer")
        reject_recharge(record.pk, reviewed_by=reviewer)
        replay = self.send(f"/shop_recharge {self.tx_id}")
        self.assertIn("已拒绝", replay["text"])
        self.assertNotIn("待审核", replay["text"])
        for number in range(10):
            record.account.recharges.create(tx_id=f"{number:064x}", receiving_address=self.address)
        for response in (self.send("/shop_recharge"), self.send(data=f"shop:{shop.pk}:recharges:1")):
            self.assertNotIn(self.address, str(response))
            self.assertIn("上限", response["text"])
        self.assertEqual(ShopRechargeRequest.objects.count(), 11)

    def test_wallet_callbacks_are_bounded_and_validate_arguments(self):
        self.button.pk = MAX_TELEGRAM_IDENTIFIER
        for action, args in (("receipt", (MAX_TELEGRAM_IDENTIFIER, 9999)), ("add", (self.address,))):
            data = wallet_key(self.button, "打开", action, *args)["callback_data"]
            self.assertLessEqual(len(data.encode()), 64)
            self.assertEqual(parse_wallet_callback(data).action, action)
        for data in ("w:p:2:ledger:0", "w:p:2:history:10000", "w:s:2:receipt:0:1", "w:b:2:back", "w:p:2:add"):
            self.assertIsNone(parse_wallet_callback(data))
