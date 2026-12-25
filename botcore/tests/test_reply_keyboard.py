from unittest.mock import Mock, call, patch

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from botcore.bot.transport import TelegramReplyRejected, TelegramTransport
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
        TelegramBotButton.objects.create(bot=self.bot, text="地址监控", module="tron_monitor")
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

    def test_start_sends_one_welcome_with_keyboard_and_replays_the_original_content(self):
        TelegramBotButton.objects.create(bot=self.bot, text="网页", url="https://example.com")
        button = self.keyboard_button("说明", url="https://example.com/manual")
        update = self.update(2, "/start")
        keyboard = {"keyboard": [[{"text": "说明"}]], "resize_keyboard": True}
        self.transport.send_message.side_effect = TimeoutError

        with self.assertRaises(TimeoutError):
            handle_update(update, self.transport, self.bot)

        self.transport.send_message.assert_called_once_with(chat_id=42, text="欢迎 测试用户", reply_markup=keyboard)
        button.enabled = False
        button.save(update_fields=["enabled"])
        self.bot.reply_keyboard_visible = False
        self.bot.save(update_fields=["reply_keyboard_visible"])
        self.transport.reset_mock(side_effect=True)
        self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 1)
        self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 0)
        self.transport.send_message.assert_called_once_with(chat_id=42, text="欢迎 测试用户", reply_markup=keyboard)
        self.assertEqual(TelegramBotUser.objects.get(bot=self.bot, user__telegram_id=42).message_count, 1)

    def test_start_uses_inline_fallback_and_reads_new_keyboard_settings_on_next_update(self):
        TelegramBotButton.objects.create(bot=self.bot, text="网页", url="https://example.com")
        key = self.keyboard_button("说明", url="https://example.com/help", enabled=False)
        handle_update(self.update(1, "/start"), self.transport, self.bot)
        TelegramBotButton.objects.filter(pk=key.pk).update(enabled=True, text="帮助")
        handle_update(self.update(2, "/start"), self.transport, self.bot)

        self.assertEqual(self.transport.send_message.call_args_list, [
            call(chat_id=42, text="欢迎 测试用户", reply_markup={
                "inline_keyboard": [[{"text": "网页", "url": "https://example.com"}]],
            }),
            call(chat_id=42, text="欢迎 测试用户", reply_markup={
                "keyboard": [[{"text": "帮助"}]], "resize_keyboard": True,
            }),
        ])

    def test_hot_keyboard_refresh_reuses_the_new_button_reply_once(self):
        button = self.keyboard_button("说明", url="https://example.com/old")
        handle_update(self.update(1, "/start"), self.transport, self.bot)
        previous = self.bot.users.get().keyboard_digest
        self.assertTrue(previous)
        TelegramBotButton.objects.filter(pk=button.pk).update(text="帮助", url="https://example.com/new")
        self.transport.reset_mock()

        press = self.update(2, "帮助", message_id=2)
        self.assertEqual(handle_update(press, self.transport, self.bot).replies_sent, 1)
        self.assertEqual(handle_update(press, self.transport, self.bot).replies_sent, 0)
        self.assertNotEqual(self.bot.users.get().keyboard_digest, previous)
        TelegramBotButton.objects.filter(pk=button.pk).update(url="https://example.com/latest")
        handle_update(self.update(3, "帮助", message_id=3), self.transport, self.bot)

        self.assertEqual(self.transport.send_message.call_args_list, [
            call(chat_id=42, text="https://example.com/new", reply_markup={
                "keyboard": [[{"text": "帮助"}]], "resize_keyboard": True,
            }),
            call(chat_id=42, text="https://example.com/latest", reply_markup=None),
        ])
        self.assertFalse(PrivateSupportTask.objects.exists())

    def test_changed_layout_waits_for_plain_reply_and_preserves_inline_actions(self):
        self.keyboard_button("克隆", module="clone")
        handle_update(self.update(1, "/start"), self.transport, self.bot)
        previous = self.bot.users.get().keyboard_digest
        self.keyboard_button("帮助", url="https://example.com", row=2)
        self.transport.reset_mock()

        self.assertEqual(handle_update(self.update(2, "你好"), self.transport, self.bot).replies_sent, 0)
        self.assertEqual(handle_update(self.update(3, "克隆"), self.transport, self.bot).replies_sent, 1)
        self.assertIn("inline_keyboard", self.transport.send_message.call_args.kwargs["reply_markup"])
        self.assertFalse(self.bot.clones.exists())
        self.assertEqual(self.bot.users.get().keyboard_digest, previous)

        self.assertEqual(handle_update(self.update(4, "/id"), self.transport, self.bot).replies_sent, 1)
        self.transport.send_message.assert_called_with(chat_id=42, text="用户 ID: 42", reply_markup={
            "keyboard": [[{"text": "克隆"}], [{"text": "帮助"}]], "resize_keyboard": True,
        })
        self.assertNotEqual(self.bot.users.get().keyboard_digest, previous)
        self.assertEqual(self.transport.send_message.call_count, 2)

    def test_removing_last_key_clears_only_the_matching_bot_then_restores_inline_fallback(self):
        TelegramBotButton.objects.create(bot=self.bot, text="网页", url="https://example.com")
        button = self.keyboard_button("帮助", url="https://example.com")
        other = TelegramBot.objects.create(name="另一个机器人", enabled=True)
        other.buttons.create(placement="keyboard", text="帮助", url="https://example.com")
        for bot in (self.bot, other):
            handle_update(self.update(1, "/start"), self.transport, bot)
        previous = other.users.get().keyboard_digest
        button.delete()
        self.transport.reset_mock()

        handle_update(self.update(2, "/id", chat_type="supergroup"), self.transport, self.bot)
        handle_update(self.update(2, "/id"), self.transport, other)
        handle_update(self.update(3, "/start"), self.transport, self.bot)
        handle_update(self.update(4, "/start"), self.transport, self.bot)
        self.assertEqual(self.transport.send_message.call_args_list, [
            call(chat_id=-123, text="用户 ID: 42", reply_markup=None),
            call(chat_id=42, text="用户 ID: 42", reply_markup=None),
            call(chat_id=42, text="欢迎 测试用户", reply_markup={"remove_keyboard": True}),
            call(chat_id=42, text="欢迎 测试用户", reply_markup={
                "inline_keyboard": [[{"text": "网页", "url": "https://example.com"}]],
            }),
        ])
        self.assertEqual(self.bot.users.get().keyboard_digest, "")
        self.assertEqual(other.users.get().keyboard_digest, previous)

    def test_replay_keeps_the_pending_hot_update_then_applies_a_later_removal(self):
        button = self.keyboard_button("说明", url="https://example.com")
        handle_update(self.update(1, "/start"), self.transport, self.bot)
        previous = self.bot.users.get().keyboard_digest
        TelegramBotButton.objects.filter(pk=button.pk).update(text="帮助")
        update = self.update(2, "/id")
        self.transport.send_message.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            handle_update(update, self.transport, self.bot)
        self.assertEqual(self.bot.users.get().keyboard_digest, previous)
        self.transport.reset_mock(side_effect=True)
        button.delete()

        self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 1)
        self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 0)
        handle_update(self.update(3, "/id"), self.transport, self.bot)
        handle_update(self.update(4, "/id"), self.transport, self.bot)
        self.assertEqual(self.transport.send_message.call_args_list, [
            call(chat_id=42, text="用户 ID: 42", reply_markup={
                "keyboard": [[{"text": "帮助"}]], "resize_keyboard": True,
            }),
            call(chat_id=42, text="用户 ID: 42", reply_markup={"remove_keyboard": True}),
            call(chat_id=42, text="用户 ID: 42", reply_markup=None),
        ])
        self.assertEqual(self.bot.users.get().message_count, 4)

    def test_rejected_refresh_or_removal_keeps_last_confirmed_layout_for_next_reply(self):
        button = self.keyboard_button("说明", url="https://example.com")
        handle_update(self.update(1, "/start"), self.transport, self.bot)
        TelegramBotButton.objects.filter(pk=button.pk).update(text="帮助")
        for update_id, status, expected in (
            (2, 403, {"keyboard": [[{"text": "帮助"}]], "resize_keyboard": True}),
            (4, 400, {"remove_keyboard": True}),
        ):
            with self.subTest(status=status):
                if status == 400:
                    button.delete()
                previous = self.bot.users.get().keyboard_digest
                self.transport.send_message.side_effect = TelegramReplyRejected(status)
                update = self.update(update_id, "/id")
                with self.assertLogs("botcore.services.telegram", level="ERROR"):
                    self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 0)
                self.assertEqual(self.bot.users.get().keyboard_digest, previous)
                self.transport.reset_mock(side_effect=True)

                self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 0)
                handle_update(self.update(update_id + 1, "/id"), self.transport, self.bot)
                self.transport.send_message.assert_called_once_with(
                    chat_id=42, text="用户 ID: 42", reply_markup=expected,
                )
                self.assertNotEqual(self.bot.users.get().keyboard_digest, previous)

    def test_keyboard_confirmation_failure_rolls_back_the_receipt_progress(self):
        self.keyboard_button("帮助", url="https://example.com")
        update = self.update(1, "/start")
        with patch("botcore.bot.updates.confirm_sent_keyboard", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                handle_update(update, self.transport, self.bot)
        receipt = self.bot.update_receipts.get()
        self.assertEqual(len(receipt.pending_replies), 1)
        self.assertIsNone(receipt.send_lease_id)
        self.assertEqual(self.bot.users.get().keyboard_digest, "")
        self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 1)
        self.assertEqual(self.bot.users.get().message_count, 1)
        self.assertTrue(self.bot.users.get().keyboard_digest)
        self.assertEqual(self.bot.update_receipts.get().pending_replies, [])

    def test_existing_private_user_without_digest_only_refreshes_on_an_eligible_reply(self):
        handle_update(self.update(1, "你好"), self.transport, self.bot)
        self.assertEqual(self.bot.users.get().keyboard_digest, "")
        self.keyboard_button("欢迎", module="welcome")
        self.transport.reset_mock()
        self.assertEqual(handle_update(self.update(2, "你好"), self.transport, self.bot).replies_sent, 0)
        self.assertEqual(self.bot.users.get().keyboard_digest, "")
        handle_update(self.update(3, "/id"), self.transport, self.bot)
        self.transport.send_message.assert_called_once_with(chat_id=42, text="用户 ID: 42", reply_markup={
            "keyboard": [[{"text": "欢迎"}]], "resize_keyboard": True,
        })

    def test_first_welcome_button_press_and_later_refresh_each_send_one_welcome(self):
        self.keyboard_button("欢迎", module="welcome", callback_text="按钮自定义欢迎语")
        self.assertEqual(handle_update(self.update(1, "欢迎"), self.transport, self.bot).replies_sent, 1)
        self.assertEqual(self.transport.send_message.call_args.kwargs["text"], "按钮自定义欢迎语")
        self.keyboard_button("帮助", url="https://example.com", position=2)
        self.assertEqual(handle_update(self.update(2, "欢迎"), self.transport, self.bot).replies_sent, 1)
        self.assertEqual(self.transport.send_message.call_args.kwargs["reply_markup"], {
            "keyboard": [[{"text": "欢迎"}, {"text": "帮助"}]], "resize_keyboard": True,
        })
        handle_update(self.update(3, "/id"), self.transport, self.bot)
        self.transport.send_message.assert_called_with(chat_id=42, text="用户 ID: 42", reply_markup=None)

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

    def test_hidden_keyboard_keeps_inline_welcome_for_users_who_never_received_a_keyboard(self):
        TelegramBotButton.objects.create(bot=self.bot, text="网页", url="https://example.com")
        self.bot.reply_keyboard_visible = False
        self.bot.save(update_fields=["reply_keyboard_visible"])

        handle_update(self.update(1, "你好"), self.transport, self.bot)
        self.keyboard_button("说明", url="https://example.com/manual")
        handle_update(self.update(2, "/start"), self.transport, self.bot)
        handle_update(self.update(3, "/start", chat_type="supergroup"), self.transport, self.bot)

        inline = {"inline_keyboard": [[{"text": "网页", "url": "https://example.com"}]]}
        self.assertEqual(self.transport.send_message.call_args_list, [
            call(chat_id=42, text="欢迎 测试用户", reply_markup=inline),
            call(chat_id=42, text="欢迎 测试用户", reply_markup=inline),
            call(chat_id=-123, text="欢迎 测试用户", reply_markup=inline),
        ])

    def test_hiding_a_delivered_keyboard_removes_it_once_then_restores_inline_welcome(self):
        TelegramBotButton.objects.create(bot=self.bot, text="网页", url="https://example.com")
        self.keyboard_button("说明", url="https://example.com/manual")
        handle_update(self.update(1, "/start"), self.transport, self.bot)
        self.assertTrue(self.bot.users.get().keyboard_digest)
        self.transport.reset_mock()
        self.bot.reply_keyboard_visible = False
        self.bot.save(update_fields=["reply_keyboard_visible"])

        handle_update(self.update(2, "/start"), self.transport, self.bot)
        self.assertEqual(self.bot.users.get().keyboard_digest, "")
        handle_update(self.update(3, "/start"), self.transport, self.bot)
        self.assertEqual(self.transport.send_message.call_args_list, [
            call(chat_id=42, text="欢迎 测试用户", reply_markup={"remove_keyboard": True}),
            call(chat_id=42, text="欢迎 测试用户", reply_markup={
                "inline_keyboard": [[{"text": "网页", "url": "https://example.com"}]],
            }),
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
        start = self.update(1, "/start")
        handle_update(start, self.transport, self.bot)
        inline = self.transport.send_message.call_args_list[0].kwargs["reply_markup"]["inline_keyboard"]
        self.keyboard_button("说明", url="https://example.com/manual")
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
            chat_id=42, text="https://example.com/manual",
            reply_markup={"keyboard": [[{"text": "Docs"}]], "resize_keyboard": True},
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
        self.assertEqual(self.transport.send_message.call_args.kwargs["reply_markup"], {
            "keyboard": [[{"text": "欢迎"}, {"text": "查询地址"}]], "resize_keyboard": True,
        })
        press = self.update(14, "查询地址", message_id=14)
        self.assertEqual(handle_update(press, self.transport, self.bot).replies_sent, 1)
        replies = self.transport.send_message.call_args.kwargs
        self.assertIn("/monitor", replies["text"])
        rows = replies["reply_markup"]["inline_keyboard"]
        self.assertEqual(sum(map(len, rows)), 7)
        self.assertEqual(rows[-1], [{"text": "Bark 通知", "callback_data": f"module:{monitor.pk}:tron_monitor:bark"}])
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


class KeyboardDigestMigrationTests(TransactionTestCase):
    @staticmethod
    def restore_latest_schema():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_legacy_keyboard_is_removed_once_after_upgrade_even_if_first_send_fails(self):
        self.addCleanup(self.restore_latest_schema)
        before = MigrationExecutor(connection).migrate([("botcore", "0031_telegrambotbutton_submenu")]).apps
        old = before.get_model("botcore", "TelegramBot").objects.create(
            name="旧机器人", enabled=True, welcome_message="欢迎",
        )
        old.buttons.create(placement="keyboard", text="个人中心", module="profile")
        old.buttons.create(placement="inline", text="网页", url="https://example.com")
        users = before.get_model("botcore", "TelegramUser").objects
        old.users.create(user=users.create(telegram_id=42), private_seen=True)
        old.users.create(user=users.create(telegram_id=43), private_seen=False)
        self.restore_latest_schema()
        bot = TelegramBot.objects.get(pk=old.pk)
        self.assertEqual(bot.users.get(user__telegram_id=43).keyboard_digest, "")
        bot.reply_keyboard_visible = False
        bot.save(update_fields=["reply_keyboard_visible"])
        transport = Mock(spec=TelegramTransport, telegram_bot_id=123)
        update = {"update_id": 1, "message": {
            "from": {"id": 42, "first_name": "测试用户", "is_bot": False},
            "chat": {"id": 42, "type": "private"}, "text": "/start",
        }}
        transport.send_message.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            handle_update(update, transport, bot)
        self.assertEqual(bot.users.get(user__telegram_id=42).keyboard_digest, "legacy")
        transport.send_message.side_effect = None
        handle_update(update, transport, bot)
        self.assertEqual(bot.users.get(user__telegram_id=42).keyboard_digest, "")
        handle_update({**update, "update_id": 2}, transport, bot)
        removal = call(chat_id=42, text="欢迎", reply_markup={"remove_keyboard": True})
        self.assertEqual(transport.send_message.call_args_list, [
            removal, removal,
            call(chat_id=42, text="欢迎", reply_markup={
                "inline_keyboard": [[{"text": "网页", "url": "https://example.com"}]],
            }),
        ])

    def test_existing_private_user_keeps_history_across_upgrade_and_rollback(self):
        self.addCleanup(self.restore_latest_schema)
        previous = [("botcore", "0031_telegrambotbutton_submenu")]
        target = [("botcore", "0032_telegrambotuser_keyboard_digest")]
        before = MigrationExecutor(connection).migrate(previous).apps
        bot = before.get_model("botcore", "TelegramBot").objects.create(name="旧机器人")
        user = before.get_model("botcore", "TelegramUser").objects.create(telegram_id=42)
        relation = bot.users.create(user=user, private_seen=True, message_count=7)

        after = MigrationExecutor(connection).migrate(target).apps
        links = after.get_model("botcore", "TelegramBotUser").objects.filter(pk=relation.pk)
        self.assertEqual(links.values_list("private_seen", "message_count", "keyboard_digest").get(), (True, 7, ""))
        links.update(keyboard_digest="a" * 64)
        MigrationExecutor(connection).migrate(previous)
        self.assertEqual(bot.users.values_list("private_seen", "message_count").get(), (True, 7))
        MigrationExecutor(connection).migrate(target)
        self.assertEqual(links.values_list("private_seen", "message_count", "keyboard_digest").get(), (True, 7, ""))
