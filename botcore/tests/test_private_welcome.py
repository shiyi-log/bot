import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock, patch

from django.db import OperationalError, connections
from django.test import TestCase, TransactionTestCase

from botcore.bot.transport import TelegramBotAPITransport
from botcore.bot.updates import handle_update
from botcore.models import (
    ModuleSwitch, TelegramBot, TelegramBotUser, TelegramGroupMember, TelegramUpdateReceipt, TelegramUser,
)


def message(update_id, *, private=True, text="你好"):
    return {"update_id": update_id, "message": {
        "from": {"id": 42, "first_name": "小明"},
        "chat": {"id": 42, "type": "private"} if private else {"id": -7, "type": "group"},
        "text": text,
    }}


class PrivateWelcomeTests(TestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="欢迎机器人", welcome_message="欢迎 {first_name}")
        self.transport = Mock(spec=TelegramBotAPITransport)

    def test_group_then_private_welcomes_once_per_bot_and_keeps_explicit_start(self):
        other = TelegramBot.objects.create(name="另一个机器人")
        for bot in (self.bot, other):
            for update, expected_replies in (
                (message(1, private=False), 0),
                (message(2), 1),
                (message(2), 0),
                (message(3), 0),
                (message(4, text="/start"), 1),
            ):
                self.assertEqual(handle_update(update, self.transport, bot).replies_sent, expected_replies)
            relation = TelegramBotUser.objects.get(bot=bot)
            self.assertTrue(relation.private_seen)
            self.assertEqual(relation.message_count, 4)
        self.assertEqual(TelegramUser.objects.get().message_count, 8)

    def test_self_join_counts_once_and_keeps_each_members_welcome(self):
        update = message(1, private=False)
        del update["message"]["text"]
        sender = update["message"]["from"]
        guest = {"id": 55, "first_name": "小红"}
        update["message"]["new_chat_members"] = [sender, guest, guest, {"id": 99, "is_bot": True}]
        handle_update(update, self.transport, self.bot)
        handle_update(update, self.transport, self.bot)
        self.assertEqual(
            [call.kwargs["text"] for call in self.transport.send_message.call_args_list],
            ["欢迎 小明", "欢迎 小红"],
        )
        self.assertEqual(dict(TelegramUser.objects.values_list("telegram_id", "message_count")), {42: 1, 55: 0})
        self.assertEqual(dict(self.bot.users.values_list("user__telegram_id", "message_count")), {42: 1, 55: 0})
        self.assertFalse(TelegramGroupMember.objects.exists())
        self.assertEqual(handle_update(message(2), self.transport, self.bot).replies_sent, 1)

    def test_new_member_message_count_starts_at_zero_until_the_member_speaks(self):
        update = message(1, private=False)
        del update["message"]["text"]
        update["message"]["new_chat_members"] = [{"id": 55, "first_name": "小红"}]

        handle_update(update, self.transport, self.bot)
        member = TelegramUser.objects.get(telegram_id=55)
        relation = TelegramBotUser.objects.get(bot=self.bot, user=member)
        self.assertEqual(member.message_count, 0)
        self.assertEqual(relation.message_count, 0)

        speaking_update = message(2, private=False)
        speaking_update["message"]["from"] = {"id": 55, "first_name": "小红"}
        handle_update(speaking_update, self.transport, self.bot)
        member.refresh_from_db()
        relation.refresh_from_db()
        self.assertEqual(member.message_count, 1)
        self.assertEqual(relation.message_count, 1)

    def test_invalid_private_chat_neither_welcomes_nor_consumes_first_interaction(self):
        mismatch = message(1)
        mismatch["message"]["chat"]["id"] = 55
        self.assertEqual(handle_update(mismatch, self.transport, self.bot).replies_sent, 0)
        self.assertEqual(handle_update(message(2), self.transport, self.bot).replies_sent, 1)

    def test_per_bot_welcome_off_keeps_profiles_and_only_counts_real_speech(self):
        self.bot.welcome_enabled = False
        self.bot.save(update_fields=["welcome_enabled"])
        update = message(1, private=False, text="")
        guest = {"id": 55, "first_name": "来宾"}
        update["message"]["new_chat_members"] = [guest, guest, {"id": 99, "is_bot": True}]
        for _ in range(2):
            self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 0)
        self.assertFalse(TelegramGroupMember.objects.exists())
        self.assertEqual(dict(self.bot.users.values_list("user__telegram_id", "message_count")), {42: 1, 55: 0})
        first = message(2, private=False)
        first["message"]["from"] = {**guest, "first_name": "新名"}
        handle_update(first, self.transport, self.bot)
        member = TelegramGroupMember.objects.select_related("user").get()
        self.assertEqual((member.user.telegram_id, member.user.first_name, member.message_count), (55, "新名", 1))
        self.transport.send_message.assert_not_called()

    def test_start_uses_remaining_navigation_when_bot_or_module_welcome_is_off(self):
        self.bot.buttons.create(text="欢迎入口", module="welcome")
        self.bot.buttons.create(text="说明", url="https://example.invalid/help", position=2)
        switch = ModuleSwitch.objects.create(key="welcome", enabled=True)
        for sequence, (per_bot, global_switch) in enumerate(((False, True), (True, False), (False, False)), 1):
            self.bot.welcome_enabled = per_bot
            self.bot.save(update_fields=["welcome_enabled"])
            switch.enabled = global_switch
            switch.save(update_fields=["enabled"])
            self.transport.reset_mock()
            update = message(sequence, text="/start referral")
            self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 1)
            self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 0)
            self.transport.send_message.assert_called_once_with(chat_id=42, text="主菜单", reply_markup={
                "inline_keyboard": [[{"text": "说明", "url": "https://example.invalid/help"}]],
            })
        self.bot.buttons.filter(module="").update(enabled=False)
        self.assertEqual(handle_update(message(4, text="/start"), self.transport, self.bot).replies_sent, 1)
        self.transport.send_message.assert_called_with(chat_id=42, text="当前暂无可用按钮。", reply_markup=None)
        group_start = message(5, private=False, text="/start")
        self.assertEqual(handle_update(group_start, self.transport, self.bot).replies_sent, 0)

    def test_group_start_during_welcome_pause_only_shows_public_inline_actions(self):
        ModuleSwitch.objects.create(key="welcome", enabled=False)
        self.bot.buttons.create(text="欢迎入口", module="welcome")
        self.bot.buttons.create(text="仅私聊", module="profile", position=2)
        self.bot.buttons.create(text="说明", url="https://example.invalid/help", position=3)
        self.bot.buttons.create(text="底部说明", url="https://example.invalid/key", placement="keyboard")
        update = message(1, private=False, text="/start")
        self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 1)
        self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 0)
        self.transport.send_message.assert_called_once_with(chat_id=-7, text="主菜单", reply_markup={
            "inline_keyboard": [[{"text": "说明", "url": "https://example.invalid/help"}]],
        })
        self.assertFalse(self.bot.users.get().private_seen)

    def test_welcome_pause_clears_old_keyboard_and_preserves_remaining_inline_menu(self):
        self.bot.buttons.create(text="欢迎入口", module="welcome", placement="keyboard")
        self.bot.buttons.create(text="说明", url="https://example.invalid/help")
        self.assertEqual(handle_update(message(1, text="/start"), self.transport, self.bot).replies_sent, 1)
        self.assertTrue(self.bot.users.get().keyboard_digest)
        switch = ModuleSwitch.objects.create(key="welcome", enabled=False)
        self.transport.reset_mock()
        self.assertEqual(handle_update(message(2, text="/start"), self.transport, self.bot).replies_sent, 2)
        menu, hide = [sent.kwargs for sent in self.transport.send_message.call_args_list]
        self.assertEqual(menu["text"], "主菜单")
        self.assertEqual(menu["reply_markup"]["inline_keyboard"][0][0]["text"], "说明")
        self.assertEqual(hide["reply_markup"], {"remove_keyboard": True})
        self.assertFalse(self.bot.users.get().keyboard_digest)
        self.assertEqual(handle_update(message(3, text="/start"), self.transport, self.bot).replies_sent, 1)

        switch.enabled = True
        switch.save(update_fields=["enabled"])
        self.assertEqual(handle_update(message(4, text="/start"), self.transport, self.bot).replies_sent, 1)
        self.assertTrue(self.bot.users.get().keyboard_digest)
        self.bot.welcome_enabled = self.bot.inline_buttons_visible = False
        self.bot.save(update_fields=["welcome_enabled", "inline_buttons_visible"])
        self.assertEqual(handle_update(message(5, text="/start"), self.transport, self.bot).replies_sent, 1)
        self.assertEqual(self.transport.send_message.call_args.kwargs["reply_markup"], {"remove_keyboard": True})
        self.assertFalse(self.bot.users.get().keyboard_digest)
        self.assertEqual(handle_update(message(6, text="/start"), self.transport, self.bot).replies_sent, 1)
        self.transport.send_message.assert_called_with(chat_id=42, text="当前暂无可用按钮。", reply_markup=None)

    def test_welcome_pause_preserves_committed_retries_and_reopening_skips_completed_receipts(self):
        update = message(1)
        self.transport.send_message.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            handle_update(update, self.transport, self.bot)
        self.transport.reset_mock(side_effect=True)
        switch = ModuleSwitch.objects.create(key="welcome", enabled=False)
        self.bot.welcome_message = "新欢迎 {first_name}"
        self.bot.save(update_fields=["welcome_message"])
        self.assertEqual(handle_update(update, self.transport, self.bot).replies_sent, 1)
        self.transport.send_message.assert_called_once_with(chat_id=42, text="欢迎 小明", reply_markup=None)
        skipped = message(2)
        skipped["message"]["from"]["id"] = skipped["message"]["chat"]["id"] = 43
        self.assertEqual(handle_update(skipped, self.transport, self.bot).replies_sent, 0)
        switch.enabled = True
        switch.save(update_fields=["enabled"])
        for replay in (update, skipped, {**skipped, "update_id": 3}):
            self.assertEqual(handle_update(replay, self.transport, self.bot).replies_sent, 0)
        self.assertEqual(dict(self.bot.users.values_list("user__telegram_id", "message_count")), {42: 1, 43: 2})
        self.assertEqual(handle_update(message(4, text="/start"), self.transport, self.bot).replies_sent, 1)
        self.transport.send_message.assert_called_with(chat_id=42, text="新欢迎 小明", reply_markup=None)

    def test_command_or_disabled_first_contact_does_not_trigger_a_later_welcome(self):
        for enabled, text, replies in ((True, "/id", 1), (False, "你好", 0)):
            bot = TelegramBot.objects.create(name="首次接触", welcome_enabled=enabled)
            self.assertEqual(handle_update(message(1, text=text), self.transport, bot).replies_sent, replies)
            bot.welcome_enabled = True
            bot.save(update_fields=["welcome_enabled"])
            self.assertEqual(handle_update(message(2), self.transport, bot).replies_sent, 0)
            self.assertEqual(handle_update(message(3, text="/start"), self.transport, bot).replies_sent, 1)

    def test_failed_reply_planning_rolls_back_private_flag_and_counters(self):
        handle_update(message(1, private=False), self.transport, self.bot)
        with patch("botcore.middleware.welcome.build_reply_markup", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                handle_update(message(2), self.transport, self.bot)
        self.assertFalse(TelegramUpdateReceipt.objects.filter(update_id=2).exists())
        self.assertFalse(self.bot.users.get().private_seen)
        self.assertEqual(self.bot.users.get().message_count, 1)
        self.assertEqual(TelegramUser.objects.get().message_count, 1)
        self.assertEqual(handle_update(message(2), self.transport, self.bot).replies_sent, 1)


class ConcurrentPrivateWelcomeTests(TransactionTestCase):
    def test_two_private_updates_plan_only_one_first_welcome(self):
        bot = TelegramBot.objects.create(name="并发欢迎", welcome_message="欢迎")
        handle_update(message(1, private=False), Mock(spec=TelegramBotAPITransport), bot)
        ready = Barrier(2, timeout=10)

        def submit(update_id):
            transport = Mock(spec=TelegramBotAPITransport)
            try:
                ready.wait()
                for attempt in range(10):
                    try:
                        return handle_update(message(update_id), transport, bot)
                    except OperationalError as exc:
                        # SQLite 内存库可能拒绝并发写，模拟轮询用同一更新编号重试。
                        if "locked" not in str(exc) or attempt == 9:
                            raise
                        time.sleep(0.02)
            finally:
                connections.close_all()

        # 独立检查事务提交的待发回复，避免将外部发送后的确认窗口计入首次判断。
        with patch("botcore.bot.updates._send_pending_replies", return_value=0), ThreadPoolExecutor(2) as pool:
            list(pool.map(submit, [2, 3]))

        replies = bot.update_receipts.filter(update_id__in=(2, 3)).values_list("pending_replies", flat=True)
        self.assertCountEqual(replies, [[], [{"chat_id": 42, "text": "欢迎", "reply_markup": None}]])
        self.assertEqual(bot.users.get().message_count, 3)
        self.assertTrue(bot.users.get().private_seen)
