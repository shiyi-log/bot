"""使用真实更新入口和假传输验证 ID 查询及分享结果。"""

from itertools import count
from unittest.mock import Mock

from django.test import TestCase

from botcore.bot.transport import TelegramTransport
from botcore.bot.updates import handle_update
from botcore.models import (
    PrivateSupportTask,
    TelegramBot,
    TelegramBotButton,
    TelegramGroup,
    TelegramUpdateReceipt,
    TelegramUser,
)


class IdQueryTests(TestCase):
    USER = 7000000001
    OTHER = 7000000002
    CHAT = -1001234567890

    def setUp(self):
        self.bot = TelegramBot.objects.create(name="查询", enabled=True, telegram_id=901, welcome_enabled=False)
        self.transport = Mock(spec=TelegramTransport)
        self.transport.telegram_bot_id = self.bot.telegram_id
        self.numbers = count(100)

    def button(self, module, placement="keyboard", **fields):
        return TelegramBotButton.objects.create(
            bot=self.bot, module=module, text="查询" + module, placement=placement, position=next(self.numbers), **fields,
        )

    def message(self, user=USER, **fields):
        number = next(self.numbers)
        return {"update_id": number, "message": {
            "message_id": number, "from": {"id": user}, "chat": {"id": user, "type": "private"}, **fields,
        }}

    def send(self, update):
        result = handle_update(update, self.transport, self.bot)
        self.assertEqual(result.replies_sent, 1)
        return self.transport.send_message.call_args.kwargs

    def click(self, button, chat_type="private", chat_id=USER):
        number = next(self.numbers)
        return self.send({"update_id": number, "callback_query": {
            "id": f"cb-{number}", "from": {"id": self.USER}, "data": f"module:{button.pk}:{button.module}",
            "message": {"message_id": number, "chat": {"id": chat_id, "type": chat_type}},
        }})

    def assert_id(self, reply, label, identifier):
        self.assertIn(f"{label} ID：\n{identifier}", reply["text"])
        entity, = reply["entities"]
        self.assertEqual(entity["type"], "code")
        start = entity["offset"] * 2
        end = start + entity["length"] * 2
        self.assertEqual(reply["text"].encode("utf-16-le")[start:end].decode("utf-16-le"), str(identifier))

    def test_user_keyboard_shows_self_then_selects_user_and_restores_current_keyboard(self):
        button = self.button("user_id", callback_text="✨你的 ID\n\n{content}")
        reply = self.send(self.message(text=button.text))
        self.assertTrue(reply["text"].startswith("✨你的 ID\n\n"))
        self.assert_id(reply, "用户", self.USER)
        selector = reply["reply_markup"]["keyboard"][0][0]["request_users"]
        self.assertEqual(selector["max_quantity"], 1)
        self.assertNotIn("request_name", selector)
        button.text = "新的按键"
        button.save()
        for fields in ({"users_shared": {"users": [{"user_id": self.OTHER}], "request_id": selector["request_id"]}},
                       {"user_shared": {"user_id": self.OTHER, "request_id": selector["request_id"]}}):
            reply = self.send(self.message(**fields))
            self.assert_id(reply, "用户", self.OTHER)
            self.assertEqual(reply["reply_markup"]["keyboard"], [[{"text": button.text}]])
        self.assertFalse(TelegramUser.objects.filter(telegram_id=self.OTHER).exists())

    def test_private_chat_picker_uses_the_button_for_chat_type_and_needs_no_admin_rights(self):
        for module, label in (("group_id", "群组"), ("channel_id", "频道")):
            with self.subTest(module=module):
                button = self.button(module, "inline")
                reply = self.click(button)
                selector = reply["reply_markup"]["keyboard"][0][0]["request_chat"]
                request_id = selector["request_id"]
                self.assertTrue(-(2**31) <= request_id < 2**31)
                self.assertEqual(selector, {"chat_is_channel": module == "channel_id", "request_id": request_id})
                fields = {"request_id": request_id, "chat_id": self.CHAT}
                reply = self.send(self.message(chat_shared=fields))
                self.assert_id(reply, label, self.CHAT)
                self.assertEqual(reply["reply_markup"], {"remove_keyboard": True})
        self.assertFalse(TelegramGroup.objects.exists())

    def test_selection_cannot_switch_user_bot_or_module_or_reuse_hidden_button(self):
        button = self.button("group_id")
        markup = self.send(self.message(text=button.text))["reply_markup"]
        fields = {"request_id": markup["keyboard"][0][0]["request_chat"]["request_id"], "chat_id": self.CHAT}
        self.assertIn("失效", self.send(self.message(user=self.OTHER, chat_shared=fields))["text"])
        other = TelegramBot.objects.create(name="其他", enabled=True, telegram_id=902, welcome_enabled=False)
        self.transport.telegram_bot_id = other.telegram_id
        handle_update(self.message(chat_shared=fields), self.transport, other)
        self.assertIn("失效", self.transport.send_message.call_args.kwargs["text"])
        self.transport.telegram_bot_id = self.bot.telegram_id
        for module, enabled, visible in (("channel_id", True, True), ("group_id", False, True), ("group_id", True, False)):
            button.module, button.enabled = module, enabled
            button.save()
            TelegramBot.objects.filter(pk=self.bot.pk).update(reply_keyboard_visible=visible)
            result = self.send(self.message(chat_shared=fields))
            self.assertIn("失效", result["text"])
            if not visible:
                self.assertEqual(result["reply_markup"], {"remove_keyboard": True})

    def test_inline_in_groups_returns_current_ids_without_private_keyboard(self):
        user = self.button("user_id", "inline")
        group = self.button("group_id", "inline")
        channel = self.button("channel_id", "inline")
        for kind in ("group", "supergroup"):
            self.assert_id(self.click(user, kind, self.CHAT), "用户", self.USER)
            reply = self.click(group, kind, self.CHAT)
            self.assert_id(reply, "群组", self.CHAT)
            self.assertIsNone(reply["reply_markup"])
            self.assertIn("私聊", self.click(channel, kind, self.CHAT)["text"])
        self.assertNotIn("entities", self.click(user, "private", self.OTHER))

    def test_private_auto_query_ignores_forwarded_commands_and_button_text(self):
        button = self.button("group_id")
        for text, fields, label, expected in (
            ("/start", {"forward_origin": {"type": "user", "sender_user": {"id": self.OTHER}}}, "用户", self.OTHER),
            (button.text, {"forward_origin": {"type": "channel", "chat": {"id": self.CHAT}}}, "频道", self.CHAT),
            ("/id", {"forward_origin": {"type": "chat", "sender_chat": {"type": "supergroup", "id": self.CHAT}}},
             "群组", self.CHAT),
            ("/shop_recharge", {"forward_from": {"id": self.OTHER}}, "用户", self.OTHER),
            ("转发", {"forward_from_chat": {"type": "channel", "id": self.CHAT}}, "频道", self.CHAT),
        ):
            with self.subTest(text=text):
                reply = self.send(self.message(text=text, **fields))
                self.assert_id(reply, label, expected)
                self.assertIsNone(reply["reply_markup"])
        self.assertFalse(PrivateSupportTask.objects.exists())

    def test_hidden_or_invalid_source_never_displays_sender_or_guesses_an_id(self):
        for fields in (
            {"forward_origin": {"type": "hidden_user", "sender_user_name": "测试姓名"},
             "forward_from": {"id": self.OTHER}, "contact": {"user_id": self.OTHER}},
            {"forward_sender_name": "测试姓名"},
            {"forward_origin": {"type": "channel", "chat": {"id": 1}}},
            {"forward_origin": {"type": "chat", "sender_chat": {"id": self.CHAT}}},
            {"contact": {"phone_number": "00000000"}},
            {"forward_origin": {"type": "user", "sender_user": {"id": True}}},
            {"forward_origin": []}, {"chat_shared": {}}, {"users_shared": None},
        ):
            reply = self.send(self.message(**fields))
            self.assertNotIn("entities", reply)
            self.assertNotIn(str(self.USER), reply["text"])
            self.assertNotIn("测试姓名", str(reply))
        self.assertFalse(PrivateSupportTask.objects.exists())

    def test_contact_replay_after_timeout_keeps_only_the_result(self):
        update = self.message(contact={"user_id": self.OTHER, "first_name": "测试姓名", "phone_number": "+000098765"})
        self.transport.send_message.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            handle_update(update, self.transport, self.bot)
        pending = TelegramUpdateReceipt.objects.get().pending_replies
        self.assertNotIn("测试姓名", str(pending))
        self.assertNotIn("+000098765", str(pending))
        self.transport.send_message.side_effect = None
        self.assert_id(self.send(update), "用户", self.OTHER)
        self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 0)
        self.assertFalse(PrivateSupportTask.objects.exists())
