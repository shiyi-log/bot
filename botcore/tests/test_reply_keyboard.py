from unittest.mock import Mock, call

from django.test import TestCase

from botcore.bot.transport import TelegramTransport
from botcore.bot.updates import handle_update
from botcore.models import (
    BotSupportSettings,
    PrivateSupportTask,
    TelegramBot,
    TelegramBotButton,
    TelegramBotUser,
    TelegramModuleClone,
    TronSubscription,
    TronSubscriptionDraft,
)


class ReplyKeyboardTests(TestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="测试机器人", enabled=True, welcome_message="欢迎 {first_name}")
        self.transport = Mock(spec=TelegramTransport)
        self.transport.telegram_bot_id = 123

    def keyboard_button(self, text, **fields):
        return TelegramBotButton.objects.create(
            bot=self.bot, placement=TelegramBotButton.Placement.KEYBOARD, text=text, **fields,
        )

    def update(self, update_id, text, *, chat_type="private", is_bot=False, message_id=None):
        return {"update_id": update_id, "message": {
            "from": {"id": 42, "first_name": "测试用户", "is_bot": is_bot},
            "chat": {"id": 42 if chat_type == "private" else -123, "type": chat_type},
            "message_id": message_id,
            "text": text,
        }}

    def test_first_private_welcome_attaches_active_keyboard_in_row_order(self):
        self.keyboard_button("第二行", url="https://example.com/manual", row=2)
        self.keyboard_button("欢迎消息", module="welcome", position=2)
        self.keyboard_button("第一项", url="https://example.com/help")
        self.keyboard_button("停用项", module="welcome", position=3, enabled=False)

        result = handle_update(self.update(1, "你好"), self.transport, self.bot)

        self.assertEqual(result.replies_sent, 1)
        self.transport.send_message.assert_called_once_with(chat_id=42, text="欢迎 测试用户", reply_markup={
            "keyboard": [[{"text": "第一项"}, {"text": "欢迎消息"}], [{"text": "第二行"}]],
            "resize_keyboard": True,
        })

    def test_start_sends_both_placements_and_only_retries_the_unconfirmed_reply(self):
        TelegramBotButton.objects.create(bot=self.bot, text="网页", url="https://example.com")
        button = self.keyboard_button("说明", url="https://example.com/manual")
        update = self.update(2, "/start")
        keyboard = {"keyboard": [[{"text": "说明"}]], "resize_keyboard": True}
        self.transport.send_message.side_effect = [None, TimeoutError]

        with self.assertRaises(TimeoutError):
            handle_update(update, self.transport, self.bot)

        self.assertEqual(self.transport.send_message.call_args_list, [
            call(chat_id=42, text="欢迎 测试用户", reply_markup={
                "inline_keyboard": [[{"text": "网页", "url": "https://example.com"}]],
            }),
            call(chat_id=42, text="请选择下方菜单。", reply_markup=keyboard),
        ])
        button.enabled = False
        button.save(update_fields=["enabled"])
        self.bot.reply_keyboard_visible = False
        self.bot.save(update_fields=["reply_keyboard_visible"])
        self.transport.reset_mock(side_effect=True)
        self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 1)
        self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 0)
        self.transport.send_message.assert_called_once_with(chat_id=42, text="请选择下方菜单。", reply_markup=keyboard)
        self.assertEqual(TelegramBotUser.objects.get(bot=self.bot, user__telegram_id=42).message_count, 1)

    def test_group_start_and_new_member_welcome_keep_inline_buttons_only(self):
        TelegramBotButton.objects.create(bot=self.bot, text="网页", url="https://example.com")
        self.keyboard_button("说明", url="https://example.com/manual")
        update = self.update(4, "", chat_type="supergroup")
        update["message"]["new_chat_members"] = [{"id": 43, "first_name": "新成员"}]

        handle_update(self.update(3, "/start", chat_type="supergroup"), self.transport, self.bot)
        handle_update(update, self.transport, self.bot)

        markup = {"inline_keyboard": [[{"text": "网页", "url": "https://example.com"}]]}
        self.assertEqual(self.transport.send_message.call_args_list, [
            call(chat_id=-123, text="欢迎 测试用户", reply_markup=markup),
            call(chat_id=-123, text="欢迎 新成员", reply_markup=markup),
        ])

    def test_hidden_keyboard_is_removed_in_private_welcome_while_inline_buttons_stay_visible(self):
        TelegramBotButton.objects.create(bot=self.bot, text="网页", url="https://example.com")
        self.keyboard_button("说明", url="https://example.com/manual")
        self.bot.reply_keyboard_visible = False
        self.bot.save(update_fields=["reply_keyboard_visible"])

        handle_update(self.update(1, "你好"), self.transport, self.bot)
        handle_update(self.update(2, "/start", chat_type="supergroup"), self.transport, self.bot)

        inline = {"inline_keyboard": [[{"text": "网页", "url": "https://example.com"}]]}
        self.assertEqual(self.transport.send_message.call_args_list, [
            call(chat_id=42, text="欢迎 测试用户", reply_markup=inline),
            call(chat_id=42, text="底部键盘已隐藏。", reply_markup={"remove_keyboard": True}),
            call(chat_id=-123, text="欢迎 测试用户", reply_markup=inline),
        ])

    def test_inline_visibility_can_be_disabled_independently_of_the_keyboard(self):
        TelegramBotButton.objects.create(bot=self.bot, text="网页", url="https://example.com")
        self.keyboard_button("说明", url="https://example.com/manual")
        self.bot.inline_buttons_visible = False
        self.bot.save(update_fields=["inline_buttons_visible"])

        handle_update(self.update(1, "/start"), self.transport, self.bot)
        self.bot.reply_keyboard_visible = False
        self.bot.save(update_fields=["reply_keyboard_visible"])
        handle_update(self.update(2, "/start"), self.transport, self.bot)
        handle_update(self.update(3, "/start", chat_type="supergroup"), self.transport, self.bot)

        self.assertEqual(self.transport.send_message.call_args_list, [
            call(chat_id=42, text="欢迎 测试用户", reply_markup={
                "keyboard": [[{"text": "说明"}]], "resize_keyboard": True,
            }),
            call(chat_id=42, text="欢迎 测试用户", reply_markup={"remove_keyboard": True}),
            call(chat_id=-123, text="欢迎 测试用户", reply_markup=None),
        ])

    def test_hidden_menus_do_not_dispatch_previously_displayed_entry_points(self):
        TelegramBotButton.objects.create(bot=self.bot, text="欢迎", module="welcome")
        self.keyboard_button("说明", url="https://example.com/manual")
        start = self.update(1, "/start")
        handle_update(start, self.transport, self.bot)
        inline = self.transport.send_message.call_args_list[0].kwargs["reply_markup"]["inline_keyboard"]
        self.transport.reset_mock()
        TelegramBot.objects.filter(pk=self.bot.pk).update(inline_buttons_visible=False, reply_keyboard_visible=False)

        callback = {"update_id": 2, "callback_query": {
            "id": "test-hidden-inline-button",
            "data": inline[0][0]["callback_data"],
            "from": start["message"]["from"],
            "message": {"chat": start["message"]["chat"]},
        }}
        handle_update(callback, self.transport, self.bot)
        self.assertEqual(handle_update(self.update(3, "说明"), self.transport, self.bot).replies_sent, 0)

        self.transport.answer_callback_query.assert_called_once_with("test-hidden-inline-button")
        self.transport.send_message.assert_called_once_with(
            chat_id=42, text="这个按钮已失效。发送 /start 获取当前菜单。", reply_markup=None,
        )

    def test_link_dispatched_by_exact_text_only_for_the_current_private_keyboard(self):
        button = self.keyboard_button("Docs", url="https://example.com/manual")
        other_bot = TelegramBot.objects.create(name="另一个机器人", enabled=True, welcome_enabled=False)
        self.bot.welcome_enabled = False
        self.bot.save(update_fields=["welcome_enabled"])
        TelegramBotButton.objects.create(bot=self.bot, text="Inline", url="https://example.com/inline")

        for config, update in (
            (self.bot, self.update(5, "docs")),
            (self.bot, self.update(6, "Inline")),
            (self.bot, self.update(7, "Docs", chat_type="supergroup")),
            (self.bot, self.update(8, "Docs", is_bot=True)),
            (other_bot, self.update(9, "Docs")),
            (self.bot, self.update(18, "Docs@example_bot")),
        ):
            with self.subTest(update_id=update["update_id"]):
                self.assertEqual(handle_update(update, self.transport, config).replies_sent, 0)
        self.transport.send_message.assert_not_called()

        self.assertEqual(handle_update(self.update(10, "Docs"), self.transport, self.bot).replies_sent, 1)
        self.transport.send_message.assert_called_once_with(
            chat_id=42, text="https://example.com/manual", reply_markup=None,
        )
        button.enabled = False
        button.save(update_fields=["enabled"])
        self.assertEqual(handle_update(self.update(11, "Docs"), self.transport, self.bot).replies_sent, 0)
        self.transport.send_message.assert_called_once()

    def test_bottom_keyboard_reuses_welcome_and_monitor_modules(self):
        BotSupportSettings.objects.create(bot=self.bot, telegram_bot_id=123, admin_chat_ids=["53"])
        self.keyboard_button("欢迎", module="welcome")
        monitor = self.keyboard_button("查询地址", module="tron_monitor", position=2)
        handle_update(self.update(12, "/start"), self.transport, self.bot)
        self.transport.reset_mock()

        welcome = self.update(13, "欢迎", message_id=13)
        self.assertEqual(handle_update(welcome, self.transport, self.bot).replies_sent, 1)
        self.assertEqual(self.transport.send_message.call_args.kwargs["text"], "欢迎 测试用户")
        press = self.update(14, "查询地址", message_id=14)
        self.assertEqual(handle_update(press, self.transport, self.bot).replies_sent, 1)
        replies = self.transport.send_message.call_args.kwargs
        self.assertIn("/monitor", replies["text"])
        rows = replies["reply_markup"]["inline_keyboard"]
        self.assertEqual(sum(map(len, rows)), 6)
        self.transport.answer_callback_query.assert_not_called()
        self.assertFalse(PrivateSupportTask.objects.exists())

        callback = {"update_id": 15, "callback_query": {
            "id": "test-reply-keyboard-transfer",
            "data": rows[0][0]["callback_data"],
            "from": press["message"]["from"],
            "message": {"chat": press["message"]["chat"]},
        }}
        handle_update(callback, self.transport, self.bot)
        self.assertEqual(TronSubscriptionDraft.objects.get().button, monitor)

        handle_update(self.update(16, "欢迎", message_id=16), self.transport, self.bot)
        self.assertIn("请输入有效的 TRON 地址", self.transport.send_message.call_args.kwargs["text"])
        address = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"
        handle_update(self.update(17, address, message_id=17), self.transport, self.bot)
        self.assertEqual(TronSubscription.objects.get().address.address, address)
        self.assertFalse(PrivateSupportTask.objects.exists())

        handle_update(self.update(18, "需要帮助", message_id=18), self.transport, self.bot)
        self.assertEqual(PrivateSupportTask.objects.get().kind, PrivateSupportTask.Kind.FORWARD)

    def test_keyboard_clone_still_requires_an_inline_confirmation(self):
        self.keyboard_button("克隆", module="clone")
        handle_update(self.update(15, "/start"), self.transport, self.bot)
        self.transport.reset_mock()

        click = self.update(16, "克隆")
        self.assertEqual(handle_update(click, self.transport, self.bot).replies_sent, 1)
        self.assertFalse(self.bot.clones.exists())
        confirmation = self.transport.send_message.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]
        self.assertEqual(confirmation["text"], "确认克隆")
        self.assertEqual(handle_update(click, self.transport, self.bot).replies_sent, 0)
        TelegramBot.objects.filter(pk=self.bot.pk).update(inline_buttons_visible=False, reply_keyboard_visible=False)

        message = click["message"]
        confirmed = {"update_id": 17, "callback_query": {
            "id": "test-reply-keyboard-clone",
            "data": confirmation["callback_data"],
            "from": message["from"],
            "message": {"chat": message["chat"]},
        }}
        self.assertEqual(handle_update(confirmed, self.transport, self.bot).replies_sent, 1)
        self.assertEqual(handle_update(confirmed, self.transport, self.bot).replies_sent, 0)
        clone = TelegramModuleClone.objects.get(source=self.bot, telegram_user_id=42).clone
        self.assertFalse(clone.enabled)
        self.assertEqual(self.bot.clones.count(), 1)
