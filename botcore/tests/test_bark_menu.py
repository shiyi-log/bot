"""从真实更新入口验证私聊 Bark 菜单，所有外部传输使用替身。"""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from itertools import count
from threading import Barrier
from unittest.mock import Mock, patch

from django.db import connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone

from botcore.bot.transport import TelegramTransport
from botcore.bot.updates import handle_update
from botcore.crypto import decrypt_text
from botcore.middleware.update import build_update_pipeline
from botcore.commerce.models import ShopRechargeDraft
from botcore.models import (
    BarkBinding, BarkPersonalNotice, BarkSetupDraft, BotSupportSettings, ModuleSwitch, PrivateSupportTask, TelegramBot,
    TelegramBotButton, SupportReplyDraft, SupportReplyLink,
    TelegramLoginAccount, TelegramUpdateReceipt, TelegramUser,
)


@patch.dict(os.environ, ENABLE_BARK_NETWORK="1")
class BarkMenuTests(TestCase):
    KEY = "Synthetic-Key_ForBark"
    USER = 42

    def setUp(self):
        self.bot = TelegramBot.objects.create(
            name="测试", enabled=True, telegram_id=901, username="testbot", welcome_enabled=False,
        )
        BotSupportSettings.objects.create(bot=self.bot, telegram_bot_id=901, admin_chat_ids=["51"])
        self.update_ids = count(1)
        self.transport = Mock(spec=TelegramTransport)
        self.transport.telegram_bot_id = 901
        self.emit = Mock()
        self.handler = build_update_pipeline(handle_update, emit=self.emit)

    def message(self, text, *, user_id=USER, chat=None, **fields):
        pk = next(self.update_ids)
        return {
            "update_id": pk,
            "message": {
                "message_id": pk, "from": {"id": user_id, "is_bot": False},
                "chat": chat or {"id": user_id, "type": "private"}, "text": text, **fields,
            },
        }

    def click(self, data, *, user_id=USER):
        pk = next(self.update_ids)
        return {
            "update_id": pk,
            "callback_query": {
                "id": str(pk), "data": data, "from": {"id": user_id},
                "message": {"message_id": pk, "chat": {"id": user_id, "type": "private"}},
            },
        }

    def process(self, update):
        self.transport.send_message.reset_mock()
        self.handler(update, self.transport, bot=self.bot)
        self.transport.send_message.assert_called_once()
        reply = self.transport.send_message.call_args.kwargs
        self.assertNotIn(self.KEY, str(reply))
        self.assertNotIn(self.KEY, str(self.emit.call_args_list))
        return reply

    def buttons(self, reply):
        rows = reply["reply_markup"]["inline_keyboard"]
        entries = {entry["text"]: entry["callback_data"] for row in rows for entry in row}
        self.assertTrue(all(len(data.encode()) <= 64 for data in entries.values()))
        return entries

    def test_private_url_binding_test_pause_and_unbind_are_receipt_safe(self):
        self.assertIn("未绑定", self.process(self.message("/bark"))["text"])
        update = self.message(f"/Bark@TestBot https://api.day.app/{self.KEY}/标题/内容")
        self.transport.send_message.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.handler(update, self.transport, bot=self.bot)
        receipt = TelegramUpdateReceipt.objects.get(update_id=update["update_id"])
        self.assertNotIn(self.KEY, str(receipt.pending_replies))
        binding = BarkBinding.objects.get()
        self.assertNotIn(self.KEY, binding.device_key)
        self.assertEqual(decrypt_text(binding.device_key), self.KEY)
        self.transport.send_message.side_effect = None
        keys = self.buttons(self.process(update))
        self.assertEqual(BarkBinding.objects.get().version, binding.version)
        self.assertFalse(BarkPersonalNotice.objects.exists())
        test = self.click(keys["测试推送"])
        self.assertIn("队列", self.process(test)["text"])
        self.assertEqual(self.handler(test, self.transport, bot=self.bot).replies_sent, 0)
        self.assertEqual(BarkPersonalNotice.objects.get().binding, binding)
        paused = self.buttons(self.process(self.click(keys["暂停通知"])))
        self.assertFalse(BarkBinding.objects.get().enabled)
        self.assertNotIn("测试推送", paused)
        check = self.process(self.click(paused["恢复通知"]))
        self.assertIn("••••••••" + self.KEY[-4:], check["text"])
        self.assertNotIn(self.KEY, check["text"])
        self.assertFalse(BarkBinding.objects.get().enabled)
        active = self.buttons(self.process(self.click(self.buttons(check)["确认恢复"])))
        self.assertTrue(BarkBinding.objects.get().enabled)
        confirm = self.buttons(self.process(self.click(active["解绑设备"])))
        self.assertTrue(BarkBinding.objects.exists())
        active = self.buttons(self.process(self.click(confirm["取消"])))
        self.assertTrue(BarkBinding.objects.exists())
        confirm = self.buttons(self.process(self.click(active["解绑设备"])))
        self.assertIn("已解除", self.process(self.click(confirm["确认解绑"]))["text"])
        self.assertFalse(BarkBinding.objects.exists())

    def test_setup_button_accepts_plain_device_key_after_click(self):
        keys = self.buttons(self.process(self.message("/bark")))
        self.assertIn("设置设备密钥", keys)
        prompt = self.process(self.click(keys["设置设备密钥"]))
        self.assertIn("请直接发送 Bark 设备密钥", prompt["text"])
        draft = BarkSetupDraft.objects.get()
        self.assertTrue(draft.activated)
        self.assertGreater(draft.expires_at, timezone.now() + timedelta(minutes=9, seconds=50))
        self.process(self.message(self.KEY))
        self.assertEqual(decrypt_text(BarkBinding.objects.get().device_key), self.KEY)
        self.assertFalse(BarkSetupDraft.objects.exists())

    def test_only_direct_text_can_bind_after_setup_click(self):
        keys = self.buttons(self.process(self.message("/bark")))
        self.process(self.click(keys["设置设备密钥"]))
        for update in (
            self.message(self.KEY, forward_origin={"type": "hidden_user"}),
            self.message(f"https://api.day.app/{self.KEY}", forward_date=1000),
            self.message("", photo=[{"file_id": "synthetic"}], caption=self.KEY),
        ):
            with self.subTest(update_id=update["update_id"]):
                self.assertIn("请直接发送", self.process(update)["text"])
                self.assertTrue(BarkSetupDraft.objects.get().activated)
                self.assertFalse(BarkBinding.objects.exists())
                self.assertFalse(PrivateSupportTask.objects.exists())
        self.process(self.message(f"https://api.day.app/{self.KEY}"))
        self.assertEqual(decrypt_text(BarkBinding.objects.get().device_key), self.KEY)

    def test_disabling_bark_after_click_blocks_binding_and_support_forwarding(self):
        keys = self.buttons(self.process(self.message("/bark")))
        self.process(self.click(keys["设置设备密钥"]))
        ModuleSwitch.objects.create(key="bark", enabled=False)
        self.assertIn("已停用", self.process(self.message(self.KEY))["text"])
        self.assertFalse(BarkSetupDraft.objects.filter(activated=True).exists())
        self.assertFalse(BarkBinding.objects.exists())
        self.assertFalse(PrivateSupportTask.objects.exists())

    def test_plain_message_before_setup_click_is_not_consumed_as_device_key(self):
        self.buttons(self.process(self.message("/bark")))
        self.process(self.message("普通客服消息"))
        self.assertFalse(BarkBinding.objects.exists())
        self.assertTrue(PrivateSupportTask.objects.exists())

    def test_cancel_clears_activated_setup_and_confirms(self):
        keys = self.buttons(self.process(self.message("/bark")))
        self.process(self.click(keys["设置设备密钥"]))
        cancelled = self.process(self.message("/cancel"))
        self.assertIn("已取消 Bark 设备设置", cancelled["text"])
        self.assertFalse(BarkBinding.objects.exists())

    def test_cancel_confirms_bark_and_recharge_drafts_together(self):
        keys = self.buttons(self.process(self.message("/bark")))
        self.process(self.click(keys["设置设备密钥"]))
        ShopRechargeDraft.objects.create(
            bot=self.bot, telegram_bot_id=901, telegram_user_id=self.USER, button_id=1,
            module="wallet", receiving_address="T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb",
            expires_at=timezone.now() + timedelta(minutes=10),
        )
        cancelled = self.process(self.message("/cancel"))
        self.assertIn("已取消金额输入", cancelled["text"])
        self.assertIn("已取消 Bark 设备设置", cancelled["text"])
        self.assertFalse(ShopRechargeDraft.objects.exists())
        self.assertFalse(BarkSetupDraft.objects.exists())

    def create_support_reply_draft(self, admin_id):
        task = PrivateSupportTask.objects.create(
            bot=self.bot, telegram_bot_id=901, receipt_id=1001,
            kind=PrivateSupportTask.Kind.FORWARD, chat_id=admin_id,
            actor_chat_id=self.USER, source_message_id=2001,
            status=PrivateSupportTask.Status.SENT,
        )
        link = SupportReplyLink.objects.create(
            bot=self.bot, telegram_bot_id=901, admin_chat_id=admin_id,
            admin_message_id=2002, user_chat_id=self.USER, user_message_id=2001,
            forward_task=task, expires_at=timezone.now() + timedelta(minutes=10),
        )
        return SupportReplyDraft.objects.create(
            bot=self.bot, telegram_bot_id=901, admin_chat_id=admin_id, link=link,
            expires_at=timezone.now() + timedelta(minutes=10),
        )

    def test_cancel_confirms_bark_and_support_drafts_together(self):
        keys = self.buttons(self.process(self.message("/bark", user_id=51)))
        self.process(self.click(keys["设置设备密钥"], user_id=51))
        self.create_support_reply_draft(51)
        cancelled = self.process(self.message("/cancel", user_id=51))
        self.assertIn("已取消客服回复", cancelled["text"])
        self.assertIn("已取消 Bark 设备设置", cancelled["text"])
        self.assertFalse(SupportReplyDraft.objects.exists())
        self.assertFalse(BarkSetupDraft.objects.exists())

    def test_cancel_without_an_input_state_explains_that_nothing_was_cancelled(self):
        cancelled = self.process(self.message("/cancel"))
        self.assertIn("当前没有可取消的输入", cancelled["text"])

    def test_repeated_setup_click_does_not_extend_activated_draft(self):
        keys = self.buttons(self.process(self.message("/bark")))
        self.process(self.click(keys["设置设备密钥"]))
        draft = BarkSetupDraft.objects.get()
        expiry = draft.expires_at
        self.process(self.click(keys["设置设备密钥"]))
        draft.refresh_from_db()
        self.assertEqual(draft.expires_at, expiry)

    def test_reopening_bark_invalidates_the_previous_setup_button(self):
        old_keys = self.buttons(self.process(self.message("/bark")))
        new_keys = self.buttons(self.process(self.message("/bark")))
        self.assertNotEqual(old_keys["设置设备密钥"], new_keys["设置设备密钥"])
        stale = self.process(self.click(old_keys["设置设备密钥"]))
        self.assertIn("失效", stale["text"])
        self.assertFalse(BarkSetupDraft.objects.get().activated)

    def test_support_admin_can_setup_bark_from_the_button(self):
        keys = self.buttons(self.process(self.message("/bark", user_id=51)))
        self.assertIn("设置设备密钥", keys)
        self.process(self.click(keys["设置设备密钥"], user_id=51))
        self.process(self.message(self.KEY, user_id=51))
        self.assertEqual(decrypt_text(BarkBinding.objects.get().device_key), self.KEY)

    def test_expired_setup_draft_is_removed_before_plain_message_processing(self):
        keys = self.buttons(self.process(self.message("/bark")))
        self.process(self.click(keys["设置设备密钥"]))
        BarkSetupDraft.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.process(self.message("普通客服消息"))
        self.assertFalse(BarkSetupDraft.objects.exists())
        self.assertFalse(BarkBinding.objects.exists())
        self.assertTrue(PrivateSupportTask.objects.exists())

    def test_expired_bare_key_is_not_forwarded_to_support(self):
        keys = self.buttons(self.process(self.message("/bark")))
        self.process(self.click(keys["设置设备密钥"]))
        BarkSetupDraft.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        update = self.message(self.KEY)
        self.transport.send_message.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.handler(update, self.transport, bot=self.bot)
        receipt = TelegramUpdateReceipt.objects.get(update_id=update["update_id"])
        self.assertNotIn(self.KEY, str(receipt.pending_replies))
        self.assertFalse(BarkSetupDraft.objects.exists())
        self.transport.send_message.side_effect = None
        reply = self.process(update)
        self.assertIn("设置窗口已过期", reply["text"])
        self.assertFalse(PrivateSupportTask.objects.exists())
        self.assertFalse(BarkBinding.objects.exists())

    def test_admin_key_in_media_caption_never_consumes_support_reply_draft(self):
        keys = self.buttons(self.process(self.message("/bark", user_id=51)))
        self.process(self.click(keys["设置设备密钥"], user_id=51))
        support = self.create_support_reply_draft(51)
        for expired in (False, True):
            with self.subTest(expired=expired):
                if expired:
                    BarkSetupDraft.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
                update = self.message("", user_id=51, photo=[{"file_id": "synthetic"}], caption=self.KEY)
                self.assertIn("已过期" if expired else "请直接发送", self.process(update)["text"])
                self.assertEqual(SupportReplyDraft.objects.get(), support)
                self.assertFalse(PrivateSupportTask.objects.filter(kind=PrivateSupportTask.Kind.REPLY).exists())
                self.assertFalse(BarkBinding.objects.exists())

    def test_expired_bare_key_is_not_used_as_admin_support_reply(self):
        keys = self.buttons(self.process(self.message("/bark", user_id=51)))
        self.process(self.click(keys["设置设备密钥"], user_id=51))
        draft = self.create_support_reply_draft(51)
        BarkSetupDraft.objects.filter(user__telegram_id=51).update(
            expires_at=timezone.now() - timedelta(seconds=1),
        )
        reply = self.process(self.message(self.KEY, user_id=51))
        self.assertIn("设置窗口已过期", reply["text"])
        self.assertFalse(BarkBinding.objects.exists())
        self.assertFalse(BarkSetupDraft.objects.exists())
        self.assertEqual(SupportReplyDraft.objects.get(), draft)
        self.assertFalse(PrivateSupportTask.objects.filter(kind=PrivateSupportTask.Kind.REPLY).exists())
        self.process(self.message("正常客服回复", user_id=51))
        self.assertEqual(PrivateSupportTask.objects.get(kind=PrivateSupportTask.Kind.REPLY).chat_id, self.USER)

    def test_invalid_setup_input_deactivates_the_draft_for_a_new_click(self):
        keys = self.buttons(self.process(self.message("/bark")))
        self.process(self.click(keys["设置设备密钥"]))
        failed = self.process(self.message("bad"))
        self.assertIn("格式无效", failed["text"])
        draft = BarkSetupDraft.objects.get()
        self.assertFalse(draft.activated)
        self.assertFalse(BarkBinding.objects.exists())
        self.process(self.click(keys["设置设备密钥"]))
        self.process(self.message(self.KEY))
        self.assertTrue(BarkBinding.objects.exists())

    def test_old_tampered_other_user_and_cross_bot_clicks_do_not_manage_another_device(self):
        keys = self.buttons(self.process(self.message(f"/bark {self.KEY}")))
        self.assertIn("失效", self.process(self.click(keys["测试推送"], user_id=43))["text"])
        self.assertIn("失效", self.process(self.click(keys["测试推送"].replace(":test:", ":unbind:")))["text"])
        self.transport.telegram_bot_id = 902
        self.assertIn("失效", self.process(self.click(keys["测试推送"]))["text"])
        self.transport.telegram_bot_id = 901
        self.assertFalse(BarkPersonalNotice.objects.exists())
        confirm = self.buttons(self.process(self.click(keys["解绑设备"])))
        self.process(self.message("/bark OtherSynthetic-Key"))
        self.assertIn("失效", self.process(self.click(confirm["确认解绑"]))["text"])
        self.assertEqual(decrypt_text(BarkBinding.objects.get().device_key), "OtherSynthetic-Key")

    @patch.dict(os.environ, ENABLE_TELEGRAM_ACCOUNT_NETWORK="1")
    def test_private_chat_toggle_requires_matching_logged_in_account_and_is_opt_in(self):
        keys = self.buttons(self.process(self.message(f"/bark {self.KEY}")))
        self.assertFalse(BarkBinding.objects.get().private_account_id)
        account = TelegramLoginAccount.objects.create(
            phone="synthetic", label="合成账号", telegram_id=43,
            status=TelegramLoginAccount.Status.LOGGED_IN, session_string="synthetic-session",
        )
        self.assertIn("本人", self.process(self.click(keys["开启私聊提醒"]))["text"])
        self.assertFalse(BarkBinding.objects.get().private_account_id)
        account.telegram_id = self.USER
        account.save(update_fields=["telegram_id"])
        active = self.buttons(self.process(self.click(keys["开启私聊提醒"])))
        self.assertEqual(BarkBinding.objects.get().private_account, account)
        self.assertIn("私聊提醒：已开启", self.process(self.message("/bark"))["text"])
        account.status = TelegramLoginAccount.Status.SESSION_EXPIRED
        account.save(update_fields=["status"])
        self.assertIn("私聊提醒：已暂停", self.process(self.message("/bark"))["text"])
        self.process(self.click(active["关闭私聊提醒"]))
        self.assertIsNone(BarkBinding.objects.get().private_account)

    def test_malformed_pasted_and_forwarded_inputs_never_reach_customer_support(self):
        url = f"https://api.day.app/{self.KEY}"
        for update in (
            self.message(f"/bark {self.KEY}", chat={"id": -201, "type": "group"}),
            self.message(f"/bark {self.KEY}", chat={"id": 43, "type": "private"}),
            self.message(f"/bark {self.KEY}", forward_origin={"type": "user", "sender_user": {"id": 44}}),
            self.message(f"/bark@ {self.KEY}"),
            self.message(f"/bark https://example.invalid/{self.KEY}"),
            self.message(url),
            self.message("链接", entities=[{"type": "text_link", "url": url}]),
            self.message("", photo=[{"file_id": "synthetic"}], caption=url),
            self.message("", photo=[{"file_id": "synthetic"}], caption="链接", caption_entities=[{"url": url}]),
        ):
            self.process(update)
        wrong_bot = self.message(f"/bark@otherbot {self.KEY}")
        self.assertEqual(self.handler(wrong_bot, self.transport, bot=self.bot).replies_sent, 0)
        self.assertFalse(BarkBinding.objects.exists())
        self.assertFalse(PrivateSupportTask.objects.exists())
        self.handler(self.message("普通客服消息"), self.transport, bot=self.bot)
        self.assertEqual(PrivateSupportTask.objects.get().kind, PrivateSupportTask.Kind.FORWARD)

    def test_monitor_submenu_can_be_disabled_without_removing_the_private_command(self):
        button = TelegramBotButton.objects.create(bot=self.bot, module="tron_monitor", text="地址监控")
        self.process(self.message("/bark"))
        entry = f"module:{button.pk}:tron_monitor:bark"
        self.assertIn("未绑定", self.process(self.click(entry))["text"])
        button.submenu = {"bark": {"text": "设备", "row": 4, "position": 1, "enabled": False}}
        button.save(update_fields=["submenu"])
        self.assertIn("已停用", self.process(self.click(entry))["text"])
        self.assertIn("未绑定", self.process(self.message("/bark"))["text"])


@skipUnlessDBFeature("has_select_for_update")
class ConcurrentBarkSetupTests(TransactionTestCase):
    @patch.dict(os.environ, ENABLE_BARK_NETWORK="1")
    def test_two_private_inputs_consume_one_activated_draft_once(self):
        bot = TelegramBot.objects.create(name="并发设置", enabled=True, telegram_id=901, welcome_enabled=False)
        user = TelegramUser.objects.create(telegram_id=42)
        BarkSetupDraft.objects.create(
            bot=bot, telegram_bot_id=901, user=user, activated=True,
            expires_at=timezone.now() + timedelta(minutes=10),
        )
        ready = Barrier(2, timeout=15)

        def submit(update_id):
            key = f"Synthetic-Bark-Key-{update_id}"
            update = {"update_id": update_id, "message": {
                "message_id": update_id, "from": {"id": 42}, "chat": {"id": 42, "type": "private"},
                "text": key,
            }}
            transport = Mock(spec=TelegramTransport, telegram_bot_id=901)
            try:
                ready.wait()
                handle_update(update, transport, bot=bot)
                replies = [call.kwargs["text"] for call in transport.send_message.call_args_list]
                self.assertNotIn(key, str(replies))
                return key if any("绑定成功" in text for text in replies) else None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            accepted = [key for key in workers.map(submit, (1, 2)) if key]

        self.assertEqual(len(accepted), 1)
        self.assertEqual(decrypt_text(BarkBinding.objects.get().device_key), accepted[0])
        self.assertFalse(BarkSetupDraft.objects.exists())
        self.assertEqual(TelegramUpdateReceipt.objects.count(), 2)
