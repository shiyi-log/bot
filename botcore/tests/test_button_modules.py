"""离线验证已配置的 Telegram 模块按钮。"""

from datetime import datetime, timezone as datetime_timezone
from unittest.mock import patch

from django.test import TestCase

from botcore.bot.button_modules import module_replies, monitor_address_reply, parse_button_callback
from botcore.models import TelegramBot, TelegramBotButton, TelegramModuleClone, TronAddress


class ButtonModulesTests(TestCase):
    user_id = 42
    address = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"

    def setUp(self):
        self.bot = TelegramBot.objects.create(
            name="测试机器人", enabled=True, welcome_message="你好，{first_name}！",
        )

    def button(self, module, *, position=1):
        return TelegramBotButton.objects.create(
            bot=self.bot, module=module, text="测试入口", position=position,
        )

    def click(self, data, *, chat_type="private", chat_id=None, sender_id=None):
        sender_id = sender_id or self.user_id
        return {"callback_query": {
            "id": "synthetic-callback",
            "from": {"id": sender_id, "first_name": "小明", "is_bot": False},
            "message": {"chat": {"id": chat_id or sender_id, "type": chat_type}},
            "data": data,
        }}

    def replies(self, data, **chat_options):
        callback = parse_button_callback(self.click(data, **chat_options))
        self.assertIsNotNone(callback)
        return module_replies(callback, self.bot)

    def test_callback_parser_rejects_invalid_ids_destinations_and_suffixes(self):
        signature = "a" * 22
        for data in (
            "url:1", "module:0:clone", "module:9223372036854775808:welcome",
            f"module:1:welcome:confirm:{signature}", "module:1:clone:confirm",
            "module:1:clone:confirm:a", "module:1:clone:transfer",
            "module:1:tron_monitor:unknown", f"module:1:tron_monitor:confirm:{signature}",
        ):
            with self.subTest(data=data):
                self.assertIsNone(parse_button_callback(self.click(data)))
        callback = parse_button_callback(self.click(f"module:1:clone:confirm:{signature}"))
        self.assertEqual((callback.chat_id, callback.button_id, callback.module), (self.user_id, 1, "clone"))
        self.assertEqual(callback.confirmation, signature)
        self.assertIsNone(parse_button_callback(self.click("module:1:clone", chat_id=True)))
        self.assertIsNone(parse_button_callback(self.click("module:1:clone", chat_type="channel")))

    def test_welcome_uses_clicker_and_current_flag(self):
        button = self.button(TelegramBotButton.Module.WELCOME)
        data = f"module:{button.pk}:welcome"
        result = self.replies(data, chat_type="supergroup", chat_id=-63)
        self.assertEqual(result[0]["chat_id"], -63)
        self.assertEqual(result[0]["text"], "你好，小明！")

        TelegramBot.objects.filter(pk=self.bot.pk).update(welcome_enabled=False)
        self.assertIn("已停用", self.replies(data)[0]["text"])

    def test_button_must_belong_to_bot_and_still_match_its_module(self):
        button = self.button(TelegramBotButton.Module.CLONE)
        fresh_bot = TelegramBot.objects.create(name="另一个机器人", enabled=True)
        prompt = self.replies(f"module:{button.pk}:clone")[0]
        confirmation = prompt["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        callback = parse_button_callback(self.click(confirmation))
        self.assertIn("已失效", module_replies(callback, fresh_bot)[0]["text"])

        TelegramBotButton.objects.filter(pk=button.pk).update(module=TelegramBotButton.Module.WELCOME)
        self.assertIn("已失效", module_replies(callback, self.bot)[0]["text"])
        self.assertFalse(TelegramModuleClone.objects.exists())

    def test_clone_confirms_in_private_and_creates_at_most_one_disabled_copy(self):
        button = self.button(TelegramBotButton.Module.CLONE)
        TelegramBot.objects.filter(pk=self.bot.pk).update(token_ciphertext="synthetic-source-credential")
        data = f"module:{button.pk}:clone"
        before = self.replies(data)[0]
        confirmation = before["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        self.assertTrue(confirmation.startswith(f"{data}:confirm:"))
        self.assertLessEqual(len(confirmation.encode("ascii")), 64)
        self.assertIn("私聊", self.replies(confirmation, chat_type="group", chat_id=-28)[0]["text"])
        self.assertIn("私聊", self.replies(confirmation, chat_id=97)[0]["text"])
        self.assertIn("确认无效", self.replies(confirmation, sender_id=97)[0]["text"])
        suffix = "1" if confirmation[-1] == "0" else "0"
        self.assertIn("确认无效", self.replies(confirmation[:-1] + suffix)[0]["text"])
        second_button = self.button(TelegramBotButton.Module.CLONE, position=2)
        moved_confirmation = confirmation.replace(f"module:{button.pk}:", f"module:{second_button.pk}:", 1)
        self.assertIn("确认无效", self.replies(moved_confirmation)[0]["text"])
        self.assertFalse(TelegramModuleClone.objects.exists())
        self.assertIn("副本已创建", self.replies(confirmation)[0]["text"])
        self.assertIn("已创建过", self.replies(confirmation)[0]["text"])
        request = TelegramModuleClone.objects.get(source=self.bot, telegram_user_id=self.user_id)
        self.assertFalse(request.clone.enabled)
        self.assertEqual(request.clone.token_ciphertext, "")
        self.assertEqual(request.clone.cloned_from_id, self.bot.pk)
        self.assertEqual(self.bot.clones.count(), 1)

    def test_clone_confirmation_rechecks_current_clone_flag(self):
        button = self.button(TelegramBotButton.Module.CLONE)
        data = f"module:{button.pk}:clone"
        prompt = self.replies(data)[0]
        self.assertIn("确认", prompt["text"])
        confirmation = prompt["reply_markup"]["inline_keyboard"][0][0]["callback_data"]

        TelegramBot.objects.filter(pk=self.bot.pk).update(clone_enabled=False)
        self.assertIn("已停用克隆", self.replies(confirmation)[0]["text"])
        self.assertFalse(TelegramModuleClone.objects.exists())

    def test_monitor_shortcut_keeps_identity_errors_free_of_button_copy(self):
        button = self.bot.buttons.create(module="tron_resource", text="资源", callback_text="开始监听")
        reply = self.replies(f"module:{button.pk}:tron_resource")[0]
        self.assertEqual(reply["text"], "机器人身份尚未确认，请稍后重试。")

    def test_monitor_menu_and_actions_require_the_current_enabled_button_in_private(self):
        button = self.button(TelegramBotButton.Module.TRON_MONITOR)
        other_bot = TelegramBot.objects.create(name="另一个机器人", enabled=True)
        menu_data = f"module:{button.pk}:tron_monitor"
        for data in (menu_data, f"{menu_data}:transfer"):
            with self.subTest(data=data):
                group_reply = self.replies(data, chat_type="supergroup", chat_id=-63)[0]
                self.assertIn("私聊", group_reply["text"])
                self.assertIsNone(group_reply["reply_markup"])
                self.assertIn("私聊", self.replies(data, chat_id=97)[0]["text"])

                callback = parse_button_callback(self.click(data))
                self.assertIsNotNone(callback)
                self.assertIn("已失效", module_replies(callback, other_bot)[0]["text"])

        TelegramBotButton.objects.filter(pk=button.pk).update(enabled=False)
        for data in (menu_data, f"{menu_data}:transfer"):
            with self.subTest(disabled_data=data):
                reply = self.replies(data)[0]
                self.assertIn("已失效", reply["text"])
                self.assertIsNone(reply["reply_markup"])

    @patch("botcore.tron.providers.configure_tron_provider")
    def test_monitor_reads_only_an_entered_existing_private_snapshot(self, configure_provider):
        button = self.button(TelegramBotButton.Module.TRON_MONITOR)
        snapshot = TronAddress.objects.create(
            address=self.address, label="内部标签", status=TronAddress.Status.OK,
            balance_sun=1_234_567, usdt_balance_sun=2_500_000,
            last_checked_at=datetime(2026, 12, 10, tzinfo=datetime_timezone.utc),
        )
        data = f"module:{button.pk}:tron_monitor"
        command = f"/monitor {self.address}"
        self.assertIn("/monitor", self.replies(data)[0]["text"])
        self.assertIn("私聊", self.replies(data, chat_type="supergroup", chat_id=-63)[0]["text"])
        self.assertIn("私聊", monitor_address_reply(command, self.bot, "supergroup"))
        self.assertIn("有效", monitor_address_reply("/monitor invalid", self.bot, "private"))
        result = monitor_address_reply(command, self.bot, "private")
        self.assertIn("TRX：1.234567", result)
        self.assertIn("USDT：2.500000", result)
        self.assertIn("快照时间", result)
        self.assertNotIn(snapshot.label, result)

        TronAddress.objects.filter(pk=snapshot.pk).update(status=TronAddress.Status.ERROR, last_error="private error")
        failed = monitor_address_reply(command, self.bot, "private")
        self.assertIn("暂无可用", failed)
        self.assertNotIn("private error", failed)
        TronAddress.objects.filter(pk=snapshot.pk).update(enabled=False)
        self.assertIn("没有可查询", monitor_address_reply(command, self.bot, "private"))
        TelegramBotButton.objects.filter(pk=button.pk).update(enabled=False)
        self.assertIn("未启用", monitor_address_reply(command, self.bot, "private"))
        configure_provider.assert_not_called()
