"""验证通知管理从入口、签名回调到用户级规则及私聊待发任务的行为。"""

from datetime import timedelta
from itertools import count
from unittest.mock import Mock, patch

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from botcore.bot.transport import TelegramTransport
from botcore.bot.updates import handle_update
from botcore.crypto import encrypt_text
from botcore.middleware.welcome import build_welcome_markup
from botcore.models import PrivateSupportTask, TelegramBot, TelegramBotButton
from botcore.private_notices.delivery import deliver_due
from botcore.private_notices.models import NoticePreference, PrivateConnection
from botcore.private_notices.switches import allows


class NotificationSwitchTests(TestCase):
    owner = 2**52 + 879

    def setUp(self):
        self.bot = TelegramBot.objects.create(name="测试", enabled=True, telegram_id=501)
        self.transport = Mock(spec=TelegramTransport)
        self.transport.telegram_bot_id = 501
        self.ids = count(1)

    def command(self, text="/notifications", user=None):
        actor = user or self.owner
        return self.process({
            "update_id": next(self.ids), "message": {
                "chat": {"id": actor, "type": "private"}, "from": {"id": actor, "is_bot": False},
                "text": text, "message_id": 13,
            },
        })

    def callback(self, data, *, user=None, chat=None):
        actor = user or self.owner
        return {
            "update_id": next(self.ids),
            "callback_query": {
                "id": "test-click", "data": data, "from": {"id": actor, "is_bot": False},
                "message": {"chat": chat or {"id": actor, "type": "private"}, "message_id": 10},
            },
        }

    def process(self, update):
        self.transport.send_message.reset_mock()
        handle_update(update, self.transport, self.bot)
        if not self.transport.send_message.called:
            return None
        return self.transport.send_message.call_args.kwargs

    def key(self, message, label):
        buttons = [button for row in message["reply_markup"]["inline_keyboard"] for button in row]
        self.assertTrue(all(len(entry["callback_data"].encode()) <= 64 for entry in buttons))
        return next(entry["callback_data"] for entry in buttons if label in entry["text"])

    def test_inline_keyboard_and_command_open_personal_controls_without_business_access(self):
        btn = TelegramBotButton.objects.create(bot=self.bot, text="通知管理", module="notifications")
        btn.full_clean()
        self.assertIsNone(build_welcome_markup(self.bot, private_chat=False))
        reply = self.process(self.callback(f"module:{btn.pk}:notifications"))
        self.assertIn("用 /bark 开启私聊提醒", reply["text"])
        self.assertIn("用 /notify 授权并选择渠道", reply["text"])
        for name in ("TRX", "TRC10", "能量", "合约授权", "账户权限", "USDT 冻结预警与结果", "私聊第三方"):
            self.assertIn("ns:", self.key(reply, name))
        TelegramBotButton.objects.create(
            bot=self.bot, text="我的通知", module="notifications", placement="keyboard",
        )
        # 首次有效私聊还会发送原有欢迎语，模拟用户从 /start 看到键盘后点击。
        self.command("/start")
        self.assertIn("通知管理", self.command("我的通知")["text"])
        self.assertFalse(PrivateConnection.objects.exists())
        self.assertFalse(PrivateSupportTask.objects.exists())
        self.assertIn("聊天自动化", self.process(self.callback("ns:channels"))["text"])

    def test_each_owner_switch_is_scoped_stale_safe_and_survives_send_retry(self):
        initial = self.command()
        disable = self.key(initial, "TRX")
        stale = self.key(initial, "TRC10")
        self.assertIsNone(self.process(self.callback(disable, chat={"id": -9, "type": "group"})))
        self.assertIsNone(self.process(self.callback(disable, chat={"id": 9, "type": "private"})))
        self.assertIn("失效", self.process(self.callback(disable, user=909))["text"])
        self.assertIn("失效", self.process(self.callback(disable.replace(":tx:", ":au:")))["text"])
        event = self.callback(disable)
        self.transport.send_message.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.process(event)
        self.transport.send_message.side_effect = None
        reply = self.process(event)
        self.assertIsNone(self.process(event))
        self.assertIn("已关闭", reply["text"])
        self.assertIn("失效", self.process(self.callback(stale))["text"])
        self.assertEqual(NoticePreference.objects.get(owner_id=909).rules, {})
        self.assertEqual(NoticePreference.objects.get(owner_id=self.owner).rules, {"transfer": "off"})
        then = timezone.now()
        self.process(self.callback(self.key(reply, "TRX")))
        rules = NoticePreference.objects.get(owner_id=self.owner).rules
        self.assertFalse(allows(rules, "transfer", then))
        self.assertTrue(allows(rules, "transfer", timezone.now() + timedelta(seconds=1)))
        self.assertTrue(allows(rules, "authorization", then))

    def test_freeze_switch_is_independent_and_reenable_ignores_previous_events(self):
        label = "USDT 冻结预警与结果"
        disable = self.key(self.command(), label)
        reply = self.process(self.callback(disable))
        self.assertEqual(NoticePreference.objects.get().rules, {"usdt_freeze": "off"})
        then = timezone.now()
        self.process(self.callback(self.key(reply, label)))
        rules = NoticePreference.objects.get().rules
        self.assertFalse(allows(rules, "usdt_freeze", then))
        self.assertTrue(allows(rules, "usdt_freeze", timezone.now() + timedelta(seconds=1)))
        self.assertTrue(allows(rules, "transfer", then))
        self.assertTrue(allows(rules, "resource", then))

    @patch.dict("os.environ", ENABLE_PRIVATE_NOTICE_NETWORK="1")
    @patch("botcore.private_notices.providers.send_notice")
    def test_private_switch_cancels_queue_and_keeps_individual_choices(self, send):
        account = PrivateConnection.objects.create(
            bot=self.bot, telegram_bot_id=501, owner_id=self.owner, connection_hash="e" * 64, active=True,
        )
        route = account.channels.create(
            channel="pushplus", target=encrypt_text("synthetic-device"), mode="summary",
            enabled=True, enabled_at=timezone.now() - timedelta(minutes=1),
        )
        task = route.deliveries.create(revision=route.revision, body=encrypt_text("已排队的摘要"))
        self.process(self.callback(self.key(self.command(), "私聊第三方")))
        task.refresh_from_db()
        self.assertEqual((task.status, task.body), ("cancelled", ""))
        self.assertEqual(deliver_due()["sent"], 0)
        send.assert_not_called()
        self.assertIn("总开关已关闭", self.command("/notify")["text"])
        self.process(self.callback(self.key(self.command(), "私聊第三方")))
        route.refresh_from_db()
        self.assertEqual((route.enabled, route.mode), (True, "summary"))
        self.assertNotIn("总开关已关闭", self.command("/notify")["text"])


class NoticeMigrationTests(TransactionTestCase):
    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_upgrade_is_additive_without_consent_and_reverse_preserves_existing_rows(self):
        self.addCleanup(self.restore_schema)
        previous = [("private_notices", None)]
        MigrationExecutor(connection).migrate(previous)
        bot = TelegramBot.objects.create(name="迁移样本", telegram_id=111)
        for _ in range(2):
            self.restore_schema()
            self.assertFalse(PrivateConnection.objects.exists())
            self.assertFalse(NoticePreference.objects.exists())
        MigrationExecutor(connection).migrate(previous)
        self.assertEqual(TelegramBot.objects.get(pk=bot.pk).telegram_id, 111)

    def test_rollback_rejects_even_disabled_notification_buttons(self):
        self.addCleanup(self.restore_schema)
        bot = TelegramBot.objects.create(name="按钮样本", telegram_id=772)
        button = TelegramBotButton.objects.create(
            bot=bot, text="通知设置", module="notifications", enabled=False,
        )
        executor = MigrationExecutor(connection)
        current = ("botcore", "0037_notification_switches")
        previous = executor.loader.get_migration(*current).dependencies
        with self.assertRaisesMessage(IrreversibleError, "通知管理按钮"):
            executor.migrate(previous)
        button.delete()
        MigrationExecutor(connection).migrate(previous)
