"""验证运行时模块开关对新入口、旧回调、回执重放和已打开草稿的约束。"""

from datetime import timedelta
from itertools import count
from unittest.mock import Mock, patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from botcore.bot.transport import TelegramTransport
from botcore.bot.updates import handle_update
from botcore.commerce.recharges import ShopReceivingAddress, ShopRechargeRequest
from botcore.models import (
    BarkBinding, BotSupportSettings, ModuleSwitch, PrivateSupportTask, SupportReplyDraft, SupportReplyLink,
    TelegramBot, TelegramGroup,
    TelegramGroupMember, TelegramUpdateReceipt, TelegramUser, TronSubscription, TronSubscriptionDraft,
)
from botcore.private_notices.models import NoticePreference, PrivateConnection, PrivateDelivery


class BotModuleSwitchTests(TestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="测试机器人", telegram_id=123, enabled=True, welcome_message="欢迎")
        self.transport = Mock(spec=TelegramTransport)
        self.transport.telegram_bot_id = self.bot.telegram_id
        self.ids = count(100)
        BotSupportSettings.objects.create(bot=self.bot, telegram_bot_id=123, admin_chat_ids=["45"])

    def disable(self, *keys):
        for key in keys:
            ModuleSwitch.objects.create(key=key, enabled=False)

    def send(self, **fields):
        self.transport.send_message.reset_mock()
        handle_update({"update_id": next(self.ids), **fields}, self.transport, self.bot)
        if self.transport.send_message.called:
            return self.transport.send_message.call_args.kwargs

    def message(self, text, **fields):
        return self.send(message={
            "from": {"id": 41, "first_name": "样本"}, "chat": {"id": 41, "type": "private"},
            "text": text, "message_id": 9, **fields,
        })

    def click(self, data):
        return self.send(callback_query={
            "from": {"id": 41}, "id": "click", "data": data,
            "message": {"message_id": 8, "chat": {"id": 41, "type": "private"}},
        })

    def test_same_snapshot_for_whole_layout_new_snapshot_per_update(self):
        for index, entry in enumerate(("clone", "welcome", "tron_monitor", "tron_price_888", "tron_bark"), 1):
            self.bot.buttons.create(module=entry, text=entry, position=index)
        self.disable("tron", "clone")
        with CaptureQueriesContext(connection) as queries:
            rows = self.message("/start")["reply_markup"]["inline_keyboard"]
        self.assertEqual(sum(ModuleSwitch._meta.db_table in item["sql"] for item in queries), 1)
        self.assertEqual([key["text"] for key in rows[0]], ["welcome", "tron_price_888", "tron_bark"])
        self.disable("welcome")
        reply = self.message("/start")
        self.assertEqual(reply["text"], "主菜单")
        self.assertNotIn("welcome", str(reply))
        self.disable("buttons")
        self.assertIsNone(self.message("/start"))
        self.assertIn("停用", self.click(rows[0][0]["callback_data"])["text"])
        self.assertIn("用户 ID", self.message("/id")["text"])
        self.disable("telegram")
        self.assertIsNone(self.message("/id"))

    def test_welcome_pause_preserves_directory_capture_for_invited_users(self):
        self.disable("welcome")
        for member_id in (71, 72):
            self.assertIsNone(self.send(message={
                "from": {"id": 41}, "chat": {"id": -55, "type": "group"},
                "new_chat_members": [{"id": member_id, "first_name": "新用户"}],
            }))
            if member_id == 71:
                self.assertTrue(self.bot.users.filter(user__telegram_id=member_id).exists())
                self.disable("directory")
        self.assertFalse(TelegramUser.objects.filter(telegram_id=72).exists())
        self.assertFalse(TelegramGroupMember.objects.exists())

    def test_open_clone_confirmation_cannot_bypass_disabled_feature(self):
        clone = self.bot.buttons.create(module="clone", text="克隆")
        prompt = self.click(f"module:{clone.pk}:clone")
        confirm = prompt["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        self.disable("clone")
        self.assertIn("停用", self.click(confirm)["text"])
        self.assertFalse(TelegramBot.objects.filter(cloned_from=self.bot).exists())
        self.assertFalse(self.bot.module_clone_requests.exists())

    def test_feature_off_preserves_draft_and_keeps_sensitive_input_out_of_support(self):
        monitor = self.bot.buttons.create(module="tron_monitor", text="监控")
        self.disable("price_888", "bark")
        self.message("/start")
        rows = self.click(f"module:{monitor.pk}:tron_monitor")["reply_markup"]["inline_keyboard"]
        self.assertNotIn("888", str(rows))
        self.assertNotIn("Bark", str(rows))
        self.assertIn("停用", self.click(f"module:{monitor.pk}:tron_monitor:bark")["text"])
        action = f"module:{monitor.pk}:tron_monitor:transfer"
        self.click(action)
        self.disable("tron")
        self.assertIn("停用", self.click(action)["text"])
        self.assertIn("停用", self.message("T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb")["text"])
        self.assertTrue(TronSubscriptionDraft.objects.exists())
        self.assertFalse(TronSubscription.objects.exists())
        self.message("/cancel")
        self.assertFalse(TronSubscriptionDraft.objects.exists())
        self.message("/bark Synthetic-Separate-Key")
        self.message("/notify bind bark Synthetic-Separate-Key")
        self.assertFalse(BarkBinding.objects.exists())
        self.assertFalse(PrivateSupportTask.objects.exists())
        self.assertNotIn("Synthetic-Separate-Key", str(self.transport.mock_calls))

    def test_directory_off_preserves_private_state_without_profiling(self):
        self.disable("directory", "support")
        self.message("消息", chat={"id": -10, "type": "group"})
        self.assertFalse(TelegramUser.objects.exists())
        self.assertFalse(TelegramGroup.objects.exists())
        self.assertFalse(TelegramGroupMember.objects.exists())
        self.assertEqual(self.message("首次消息")["text"], "欢迎")
        self.assertIsNone(self.message("后续消息"))
        user = TelegramUser.objects.get()
        self.assertEqual((user.telegram_id, user.first_name, user.message_count), (41, "", 0))
        self.assertTrue(self.bot.users.get().private_seen)
        self.message("T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb")
        self.assertEqual(PrivateSupportTask.objects.get().kind, PrivateSupportTask.Kind.LOOKUP)

    def test_disabled_keywords_forwarded_messages_and_quote_replay(self):
        self.disable("id_query", "price_888", "usdt_price", "welcome")
        self.bot.buttons.create(module="user_id", text="查询", placement="keyboard")
        with patch("botcore.bot.updates.resolve_price_reply") as usdt, patch(
            "botcore.bot.updates.resolve_price_888_reply",
        ) as number:
            for text in ("/id", "/chatid", "查询", "/888", "地板价", "/uprice", "U价"):
                self.assertIn("停用", self.message(text)["text"])
            self.assertIn("停用", self.message("旧消息", forward_from={"id": 66})["text"])
            TelegramUpdateReceipt.objects.create(
                bot=self.bot, telegram_bot_id=123, update_id=9,
                pending_replies=[{"chat_id": 41, "price_request": {"direction": "buy"}}],
            )
            result = handle_update({
                "update_id": 9, "message": {"from": {"id": 41}, "chat": {"id": 41, "type": "private"}},
            }, self.transport, self.bot)
            self.assertEqual(result.replies_sent, 1)
            usdt.assert_not_called()
            number.assert_not_called()
        self.assertFalse(PrivateSupportTask.objects.exists())

    def test_support_off_routes_ordinary_quotes_to_lookup_and_recharge(self):
        self.enterContext(patch("botcore.network_health.recharge_ready", return_value=True))
        self.disable("support", "welcome")
        address = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"
        self.message(address, reply_to_message={"message_id": 7})
        self.assertEqual(PrivateSupportTask.objects.get().kind, PrivateSupportTask.Kind.LOOKUP)
        self.bot.buttons.create(module="recharge", text="充值")
        ShopReceivingAddress.objects.create(bot=self.bot, telegram_bot_id=123, address=address)
        guide = self.message("/shop_recharge")
        self.click(guide["reply_markup"]["inline_keyboard"][0][0]["callback_data"])
        self.message("10", reply_to_message={"message_id": 8})
        self.assertEqual(ShopRechargeRequest.objects.count(), 1)

    def test_support_off_keeps_quoted_replies_and_drafts_out_of_lookup(self):
        self.disable("support", "welcome")
        task = PrivateSupportTask.objects.create(
            bot=self.bot, telegram_bot_id=123, receipt_id=1, kind=PrivateSupportTask.Kind.FORWARD,
            chat_id=41, actor_chat_id=42, source_message_id=5, status=PrivateSupportTask.Status.SENT,
        )
        link = SupportReplyLink.objects.create(
            bot=self.bot, telegram_bot_id=123, admin_chat_id=41, admin_message_id=7,
            user_chat_id=42, user_message_id=5, forward_task=task, expires_at=timezone.now() + timedelta(hours=1),
        )
        address = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"
        self.assertIn("客服已停用", self.message(address, reply_to_message={"message_id": 7})["text"])
        SupportReplyDraft.objects.create(
            bot=self.bot, telegram_bot_id=123, admin_chat_id=41, link=link, expires_at=link.expires_at,
        )
        self.assertIn("客服已停用", self.message(address)["text"])
        self.assertTrue(SupportReplyDraft.objects.exists())
        self.assertFalse(PrivateSupportTask.objects.exclude(pk=task.pk).exists())

    def test_old_preference_buttons_and_business_authorization_revocation(self):
        rows = self.message("/notifications")["reply_markup"]["inline_keyboard"]
        self.disable("notifications")
        self.click(rows[0][0]["callback_data"])
        self.assertEqual(NoticePreference.objects.get().rules, {})
        event = {
            "id": "synthetic-scope", "user": {"id": 41, "is_bot": False}, "user_chat_id": 41, "is_enabled": True,
        }
        self.send(business_connection=event)
        route = PrivateConnection.objects.get().channels.create(
            channel="bark", enabled=True, enabled_at=timezone.now() - timedelta(seconds=20),
        )
        self.disable("private_notices")
        with patch("botcore.private_notices.incoming.network_enabled", return_value=True):
            self.send(business_message={
                "business_connection_id": event["id"], "message_id": 22, "date": int(timezone.now().timestamp()),
                "chat": {"id": 88, "type": "private"}, "from": {"id": 88, "is_bot": False}, "text": "样本",
            })
        self.assertFalse(PrivateDelivery.objects.exists())
        self.assertIn("停用", self.message("/notify")["text"])
        self.send(business_connection={**event, "is_enabled": False})
        self.assertFalse(PrivateConnection.objects.get().active)
        self.assertFalse(PrivateConnection.objects.get().channels.filter(pk=route.pk).exists())
