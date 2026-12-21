"""从 Telegram 私聊入口核验 Bark 内容选择、本人确认与后台并发变更。"""

import os
from datetime import timedelta
from functools import partial
from itertools import count
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import TestCase
from django.utils import timezone

from botcore.bot.transport import TelegramTransport
from botcore.bot.updates import handle_update
from botcore.middleware.update import build_update_pipeline
from botcore.models import BarkBinding, BarkPersonalNotice, TelegramBot, TelegramLoginAccount, TelegramUser
from botcore.private_notices.user_settings import read_notification_settings, update_notification_settings
from botcore.services.bark_personal import deliver_personal_batch, queue_private_notice
from botcore.services.bark_preview import render_preview


@patch.dict(os.environ, ENABLE_BARK_NETWORK="1", ENABLE_TELEGRAM_ACCOUNT_NETWORK="0")
class BarkContentMenuTests(TestCase):
    owner = 2**42 + 53
    key = "Synthetic-Device-Content"

    def setUp(self):
        self.bot = TelegramBot.objects.create(name="合成测试", telegram_id=912, enabled=True, welcome_enabled=False)
        self.transport = Mock(spec=TelegramTransport, telegram_bot_id=self.bot.telegram_id)
        self.events = Mock()
        self.handle = build_update_pipeline(handle_update, emit=self.events)
        self.ids = count(1)

    def command(self, key=""):
        number = next(self.ids)
        return self.send({
            "update_id": number,
            "message": {
                "message_id": number, "chat": {"type": "private", "id": self.owner},
                "from": {"id": self.owner, "is_bot": False}, "text": f"/bark {key}".strip(),
            },
        })

    def click(self, data, *, user=owner, chat=None):
        number = next(self.ids)
        return {
            "update_id": number,
            "callback_query": {
                "id": str(number), "data": data, "from": {"id": user, "is_bot": False},
                "message": {"message_id": number, "chat": chat or {"type": "private", "id": user}},
            },
        }

    def send(self, update):
        self.transport.send_message.reset_mock()
        self.handle(update, self.transport, bot=self.bot)
        self.transport.send_message.assert_called_once()
        reply = self.transport.send_message.call_args.kwargs
        self.assertNotIn(self.key, str(reply))
        self.assertNotIn(self.key, str(self.events.call_args_list))
        rows = (reply["reply_markup"] or {}).get("inline_keyboard", [])
        self.buttons = {button["text"]: button["callback_data"] for row in rows for button in row}
        for data in self.buttons.values():
            self.assertLessEqual(len(data.encode()), 64)
        return reply["text"]

    def select(self, label):
        return self.send(self.click(self.buttons[label]))

    def admin_request(self, mode):
        user = TelegramUser.objects.get(telegram_id=self.owner)
        settings = read_notification_settings(self.bot.pk, user.pk)
        update_notification_settings(
            self.bot.pk, user.pk, revision=settings.revision, switches={}, subscriptions={}, bark_content=mode,
        )

    def test_owner_previews_before_consent_and_can_restore_privacy_without_enabling_alerts(self):
        self.command()
        self.assertNotIn("推送内容", self.buttons)
        self.assertIn("推送内容：隐私", self.command(self.key))
        for mode in ("摘要", "正文"):
            with self.subTest(mode=mode):
                self.assertIn("仅提示", self.select("推送内容"))
                preview = self.select(mode)
                self.assertIn("Bark 官方服务", preview)
                self.assertIn("显示名", preview)
                self.assertIn("1000" if mode == "正文" else "不含正文", preview)
                self.select("返回选择")
                self.assertIn("推送内容：隐私", self.command())
                self.select("推送内容")
                self.select(mode)
                self.assertIn(f"推送内容：{mode}", self.select(f"确认使用{mode}"))
                self.assertIn(f"推送内容：{mode}", self.command())
                self.select("推送内容")
                self.assertIn("推送内容：隐私", self.select("隐私"))
        self.assertIsNone(BarkBinding.objects.get().private_account_id)
        self.assertFalse(BarkPersonalNotice.objects.exists())

    def test_admin_request_can_be_rejected_and_invalidates_open_confirmations(self):
        self.command(self.key)
        self.select("推送内容")
        self.select("正文")
        old = self.buttons["确认使用正文"]
        self.admin_request("summary")
        self.assertIn("失效", self.send(self.click(old)))
        text = self.command()
        self.assertIn("推送内容：隐私", text)
        self.assertIn("摘要", text)
        self.assertIn("待本人确认", text)
        self.select("推送内容")
        self.select("拒绝后台变更")
        self.assertNotIn("待本人确认", self.command())
        self.admin_request("full")
        self.command()
        self.select("推送内容")
        self.select("正文")
        self.assertIn("推送内容：正文", self.select("确认使用正文"))
        self.assertNotIn("待本人确认", self.command())
        self.admin_request("private")
        self.assertIn("推送内容：隐私", self.command())

    @patch.dict(os.environ, ENABLE_TELEGRAM_ACCOUNT_NETWORK="1")
    def test_admin_request_owner_consent_delivery_and_restriction_share_one_scope(self):
        account = TelegramLoginAccount.objects.create(
            phone="synthetic", label="合成账号", telegram_id=self.owner,
            status=TelegramLoginAccount.Status.LOGGED_IN, session_string="synthetic-session",
        )
        self.command(self.key)
        self.select("开启私聊提醒")
        api = f"/api/users/{TelegramUser.objects.get(telegram_id=self.owner).pk}/notification-settings/?bot={self.bot.pk}"

        def save(mode):
            current = self.client.get(api).json()
            response = self.client.patch(api, {
                "revision": current["revision"], "bark_content": mode,
            }, content_type="application/json")
            self.assertEqual(response.status_code, 200)
            return response.json()["bark_content"]

        def push(message_id):
            send = Mock()
            preview = partial(render_preview, SimpleNamespace(raw_text="周五一起看展"), SimpleNamespace(first_name="小李"))
            self.assertTrue(queue_private_notice(
                account_id=account.pk, telegram_user_id=self.owner, message_id=message_id,
                received_at=timezone.now() + timedelta(seconds=1), preview=preview,
            ))
            self.assertEqual(deliver_personal_batch(stopping=lambda: False, send=send)["sent"], 1)
            send.assert_called_once()
            self.assertFalse(BarkPersonalNotice.objects.filter(private_preview__isnull=False).exists())
            return send.call_args.kwargs["body"]

        self.assertEqual(save("full"), {"mode": "private", "pending": "full"})
        self.assertNotIn("小李", push(1))
        self.command()
        self.select("推送内容")
        self.select("正文")
        self.select("确认使用正文")
        self.assertIn("周五一起看展", push(2))
        self.assertNotIn("周五一起看展", self.client.get(api).content.decode())
        self.assertEqual(save("summary"), {"mode": "summary", "pending": None})
        summary = push(3)
        self.assertIn("小李", summary)
        self.assertNotIn("周五一起看展", summary)
        self.assertEqual(save("private"), {"mode": "private", "pending": None})
        self.assertNotIn("小李", push(4))

    @patch.dict(os.environ, ENABLE_TELEGRAM_ACCOUNT_NETWORK="1")
    def test_reselecting_privacy_cancels_old_confirmation_and_old_enable_button(self):
        TelegramLoginAccount.objects.create(
            phone="synthetic", label="合成账号", telegram_id=self.owner,
            status=TelegramLoginAccount.Status.LOGGED_IN, session_string="synthetic-session",
        )
        self.command(self.key)
        enable = self.buttons["开启私聊提醒"]
        self.select("推送内容")
        self.select("正文")
        old = self.buttons["确认使用正文"]
        self.select("返回选择")
        self.select("隐私")
        self.assertIn("失效", self.send(self.click(old)))
        self.assertIn("推送内容：隐私", self.command())
        self.select("推送内容")
        self.select("正文")
        self.select("确认使用正文")
        self.assertIn("失效", self.send(self.click(enable)))
        self.assertIsNone(BarkBinding.objects.get().private_account_id)
        self.command()
        self.assertIn("私聊提醒：已开启", self.select("开启私聊提醒"))
        self.assertIn("推送内容：正文", self.command())

    def test_callbacks_cannot_cross_owner_chat_device_or_mode(self):
        self.command(self.key)
        self.select("推送内容")
        self.select("摘要")
        data = self.buttons["确认使用摘要"]
        for chat in ({"id": -202, "type": "group"}, {"id": 73, "type": "private"}):
            self.assertEqual(self.handle(self.click(data, chat=chat), self.transport, bot=self.bot).replies_sent, 0)
        self.assertIn("失效", self.send(self.click(data, user=73)))
        self.assertIn("失效", self.send(self.click(data.replace(":ok_summary:", ":ok_full:"))))
        self.assertIn("推送内容：隐私", self.command())
        self.command("Second-Synthetic-Device")
        self.assertIn("失效", self.send(self.click(data)))
        self.assertIn("推送内容：隐私", self.command())

    @patch.dict(os.environ, ENABLE_TELEGRAM_ACCOUNT_NETWORK="1")
    def test_old_stop_buttons_cannot_revoke_a_new_listener_or_erase_pending_content(self):
        account = TelegramLoginAccount.objects.create(
            phone="synthetic", label="合成账号", telegram_id=self.owner,
            status=TelegramLoginAccount.Status.LOGGED_IN, session_string="synthetic-session",
        )
        self.command(self.key)
        self.select("开启私聊提醒")
        first_stop = self.buttons["关闭私聊提醒"]
        self.select("关闭私聊提醒")
        self.select("开启私聊提醒")
        before_change = self.buttons["关闭私聊提醒"]
        self.assertNotEqual(first_stop, before_change)
        self.select("推送内容")
        self.select("正文")
        self.select("确认使用正文")
        current_stop = self.buttons["关闭私聊提醒"]
        binding = BarkBinding.objects.get()
        self.assertTrue(queue_private_notice(
            account_id=account.pk, telegram_user_id=self.owner, message_id=81,
            received_at=timezone.now() + timedelta(seconds=1), preview=lambda mode: "合成正文",
        ))
        notice = BarkPersonalNotice.objects.get()
        self.assertTrue(notice.private_preview)
        for stale in (first_stop, before_change):
            # 点击旧菜单会生成新的 update_id，不能只依赖 Telegram 更新去重。
            reply = self.send(self.click(stale))
            self.assertIn("失效", reply)
            self.assertIn("私聊提醒：已开启", reply)
            self.assertIn("推送内容：正文", reply)
            self.assertEqual(BarkBinding.objects.get().private_since, binding.private_since)
            pending = BarkPersonalNotice.objects.get()
            self.assertEqual(pending.private_preview, notice.private_preview)
            self.assertEqual(pending.next_attempt_at, notice.next_attempt_at)
        self.assertIn("已关闭私聊提醒", self.send(self.click(current_stop)))
        self.assertIsNone(BarkBinding.objects.get().private_account_id)
        self.assertIsNone(BarkPersonalNotice.objects.get().private_preview)

    @patch.dict(os.environ, ENABLE_TELEGRAM_ACCOUNT_NETWORK="1")
    def test_stopping_private_alerts_and_pausing_device_revoke_old_previews(self):
        TelegramLoginAccount.objects.create(
            phone="synthetic", label="合成账号", telegram_id=self.owner,
            status=TelegramLoginAccount.Status.LOGGED_IN, session_string="synthetic-session",
        )
        self.command(self.key)
        for stop, start in (("关闭私聊提醒", "开启私聊提醒"), ("暂停通知", "恢复通知")):
            with self.subTest(stop=stop):
                if stop == "关闭私聊提醒":
                    self.select("开启私聊提醒")
                self.select("推送内容")
                self.select("摘要")
                self.select("确认使用摘要")
                self.admin_request("full")
                self.assertIn("待本人确认", self.command())
                stop_button = self.buttons[stop]
                self.select("推送内容")
                self.select("正文")
                old = self.buttons["确认使用正文"]
                self.send(self.click(stop_button))
                resumed = self.select(start)
                if start == "恢复通知":
                    self.assertIn("请核对", resumed)
                    resumed = self.select("确认恢复")
                self.assertIn("推送内容：隐私", resumed)
                self.assertNotIn("待本人确认", resumed)
                self.assertIn("失效", self.send(self.click(old)))
                self.assertIn("推送内容：隐私", self.command())

    def test_receipt_replays_the_reply_without_reapplying_an_older_consent(self):
        self.command(self.key)
        self.select("推送内容")
        self.select("正文")
        event = self.click(self.buttons["确认使用正文"])
        self.transport.send_message.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.handle(event, self.transport, bot=self.bot)
        self.transport.send_message.side_effect = None
        self.assertIn("推送内容：正文", self.command())
        self.admin_request("private")
        self.send(event)
        self.assertEqual(self.handle(event, self.transport, bot=self.bot).replies_sent, 0)
        self.assertIn("推送内容：隐私", self.command())
