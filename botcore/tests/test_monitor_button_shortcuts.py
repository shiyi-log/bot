"""从控制台按钮配置到 Telegram 私聊直达监听功能，传输使用替身。"""

from datetime import timedelta
from itertools import count
from unittest.mock import Mock

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from botcore.bot.button_layout import build_reply_markup
from botcore.bot.transport import TelegramTransport
from botcore.bot.tron_subscription_menu import parse_subscription_callback
from botcore.bot.updates import handle_update
from botcore.middleware.update import build_update_pipeline
from botcore.models import TelegramBot, TronSubscription, TronSubscriptionDraft
from botcore.tron.addresses import hex_to_address


class MonitorButtonShortcutTests(APITestCase):
    ADDRESS = hex_to_address("41" + "22" * 20)

    def setUp(self):
        self.bot = TelegramBot.objects.create(name="监听测试", telegram_id=901, enabled=True, welcome_message="首页")
        self.transport = Mock(spec=TelegramTransport)
        self.transport.telegram_bot_id = self.bot.telegram_id
        self.handler = build_update_pipeline(handle_update, emit=Mock())
        self.numbers = count(1)

    def send(self, value, *, callback=False):
        number = next(self.numbers)
        user = {"id": 42, "is_bot": False}
        message = {"message_id": number, "chat": {"id": 42, "type": "private"}}
        if callback:
            payload = {"callback_query": {"id": str(number), "from": user, "message": message, "data": value}}
        else:
            payload = {"message": {**message, "from": user, "text": value}}
        self.transport.send_message.reset_mock()
        self.handler({"update_id": number, **payload}, self.transport, bot=self.bot)
        self.transport.send_message.assert_called_once()
        return self.transport.send_message.call_args.kwargs

    def click(self, reply, label):
        rows = reply["reply_markup"]["inline_keyboard"]
        data, = [key["callback_data"] for row in rows for key in row if key["text"] == label]
        self.assertLessEqual(len(data.encode()), 64)
        return self.send(data, callback=True)

    def test_api_and_clone_preserve_shortcuts_under_their_own_parent(self):
        all_presets = self.client.get("/api/bot-buttons/submenu-presets/").json()
        presets = all_presets["tron_monitor"]
        parent = self.bot.buttons.create(module="menu", text="我的工具")
        actions = ("transfer", "resource", "gram", "price_888", "threshold", "addresses", "bark")
        expected = []
        for row, action in enumerate(actions, 1):
            module = f"tron_{action}"
            text = presets[action]["text"]
            placement = "keyboard" if row % 2 else "inline"
            response = self.client.post("/api/bot-buttons/", {
                "bot": self.bot.pk, "parent": parent.pk, "module": module, "row": row,
                "placement": placement, "text": text, "callback_text": "快捷入口",
            }, format="json")
            self.assertEqual(response.status_code, 201, response.data)
            self.assertEqual(response.data["submenu_presets"], all_presets.get(module, {}))
            expected.append((module, text, placement, "快捷入口"))

        for row, action in enumerate(("floor", "rate", "mine"), 1):
            module = f"price_888_{action}"
            text = all_presets["tron_price_888"][action]["text"]
            for placement in ("keyboard", "inline"):
                reply = self.client.post("/api/bot-buttons/", {
                    "bot": self.bot.pk, "module": module, "row": row + 1,
                    "placement": placement, "text": text,
                }, format="json")
                self.assertEqual(reply.status_code, 201, reply.data)
                self.assertEqual(reply.data["submenu_presets"], {})

        clone = self.client.post(f"/api/bots/{self.bot.pk}/clone/", {}, format="json")
        self.assertEqual(clone.status_code, 201, clone.data)
        copied = TelegramBot.objects.get(pk=clone.data["id"]).buttons.get(module="menu")
        self.assertNotEqual(copied.pk, parent.pk)
        for menu in (parent, copied):
            self.assertEqual(menu.bot.buttons.filter(module__startswith="price_888_").count(), 6)
            self.assertEqual(list(menu.children.order_by("row").values_list(
                "module", "text", "placement", "callback_text",
            )), expected)

    def test_nested_keyboard_starts_each_subscription_and_opens_management(self):
        menu = self.bot.buttons.create(module="menu", text="工具", placement="keyboard")
        for row, action in enumerate(("transfer", "resource"), 1):
            menu.children.create(
                bot=self.bot, module=f"tron_{action}", placement="keyboard", row=row,
                text=f"快捷{row}", callback_text="引导【{content}】",
            )
        self.send("/start")
        keyboard = self.send(menu.text)["reply_markup"]["keyboard"]
        for label, action in (("快捷1", "transfer"), ("快捷2", "resource")):
            self.assertIn(label, [key["text"] for row in keyboard for key in row])
            prompt = self.send(label)
            self.assertIn("请输入要监听的 TRON 地址。", prompt["text"])
            self.assertTrue(prompt["text"].startswith("引导【") and prompt["text"].endswith("】"))
            draft = TronSubscriptionDraft.objects.get()
            self.assertEqual((draft.button.text, draft.action), (label, action))
            saved = self.send(self.ADDRESS)
            details = self.click(saved, "管理这个地址")
            self.assertTrue(details["text"].startswith("地址管理\n"))
            self.assertFalse(TronSubscriptionDraft.objects.exists())
        entry = TronSubscription.objects.get()
        self.assertIsNotNone(entry.transfer_started_at)
        self.assertIsNotNone(entry.resource_started_at)

    def test_inline_address_and_threshold_shortcuts_keep_followup_controls(self):
        self.bot.buttons.create(module="tron_transfer", text="新增")
        self.bot.buttons.create(module="tron_addresses", text="管理", row=2, callback_text="我的地址")
        self.bot.buttons.create(module="tron_threshold", text="阈值", row=3)
        home = self.send("/start")
        self.click(home, "新增")
        self.send(self.ADDRESS)
        addresses = self.click(home, "管理")
        self.assertTrue(addresses["text"].startswith("我的地址\n\n请输入要管理的地址。"))
        details = self.click(addresses, self.ADDRESS)
        metrics = self.click(details, "设置阈值")
        self.click(metrics, "能量变化")
        self.send("123")
        thresholds = self.click(home, "阈值")
        metrics = self.click(thresholds, self.ADDRESS)
        self.click(metrics, "带宽变化")
        self.send("55")
        entry = TronSubscription.objects.get()
        self.assertEqual((entry.energy_threshold, entry.bandwidth_threshold), (123, 55))

    def test_current_keyboard_shortcut_can_replace_a_subscription_input_or_remark(self):
        self.bot.buttons.create(module="tron_transfer", text="转账", placement="keyboard")
        self.bot.buttons.create(module="tron_resource", text="资源", placement="keyboard", position=2)
        self.send("/start")
        self.send("转账")
        self.assertIn("资源监听", self.send("资源")["text"])
        details = self.click(self.send(self.ADDRESS), "管理这个地址")
        self.click(details, "编辑备注")
        self.assertIn("转账监听", self.send("转账")["text"])
        self.assertEqual(TronSubscriptionDraft.objects.get().action, "transfer")
        entry = TronSubscription.objects.get()
        self.assertIsNone(entry.transfer_started_at)
        self.assertEqual(entry.remark, "")

    def test_only_current_keyboard_shortcuts_take_priority_over_remark_input(self):
        menu = self.bot.buttons.create(module="menu", text="工具", placement="keyboard")
        self.bot.buttons.create(module="tron_resource", text="首页资源", placement="keyboard", position=2)
        menu.children.create(bot=self.bot, module="tron_transfer", text="转账", placement="keyboard")
        menu.children.create(bot=self.bot, module="tron_resource", text="资源", placement="keyboard", position=2)
        self.send("/start")
        self.send("工具")
        self.send("转账")
        self.assertIn("资源监听", self.send("资源")["text"])
        details = self.click(self.send(self.ADDRESS), "管理这个地址")
        self.click(details, "编辑备注")
        self.send("首页资源")
        self.assertEqual(TronSubscription.objects.get().remark, "首页资源")
        self.assertFalse(TronSubscriptionDraft.objects.exists())

    def test_child_callbacks_open_gram_price_and_personal_bark_directly(self):
        menu = self.bot.buttons.create(module="menu", text="工具")
        prompts = {
            "tron_gram": "请输入要监听的地址。",
            "tron_price_888": "+888 价格监控",
            "tron_bark": "设备状态：未绑定",
        }
        for row, module in enumerate(prompts, 1):
            menu.children.create(bot=self.bot, module=module, row=row, text=f"入口{row}")
        children = self.click(self.send("/start"), menu.text)
        for row, (module, prompt) in enumerate(prompts.items(), 1):
            with self.subTest(module=module):
                reply = self.click(children, f"入口{row}")
                self.assertIn(prompt, reply["text"])
                self.assertFalse(TronSubscriptionDraft.objects.exists())

    def test_reconfigured_shortcut_rejects_previous_input_and_management_controls(self):
        button = self.bot.buttons.create(module="tron_transfer", text="监听")
        home = self.send("/start")
        self.click(home, "监听")
        button.module = "tron_resource"
        button.save()
        self.assertIn("已失效", self.send(self.ADDRESS)["text"])
        self.assertFalse(TronSubscription.objects.exists())
        self.assertFalse(TronSubscriptionDraft.objects.exists())
        self.assertIn("已失效", self.click(home, "监听")["text"])

        self.click(self.send("/start"), "监听")
        details = self.click(self.send(self.ADDRESS), "管理这个地址")
        confirm = self.click(details, "删除监听地址")
        button.module = "tron_addresses"
        button.save()
        self.assertIn("已失效", self.click(confirm, "确认删除")["text"])
        self.assertTrue(TronSubscription.objects.exists())

    def test_private_shortcuts_keep_parent_and_bot_boundaries(self):
        menu = self.bot.buttons.create(module="menu", text="工具")
        menu.children.create(bot=self.bot, module="tron_resource", text="开启")
        other = TelegramBot.objects.create(name="另一机器人", enabled=True, telegram_id=902)
        foreign = other.buttons.create(module="tron_transfer", text="其他")
        self.assertIsNone(build_reply_markup(self.bot, private_chat=False, parent_id=menu.pk))
        self.assertIn("已失效", self.send(f"module:{foreign.pk}:tron_transfer", callback=True)["text"])
        children = self.click(self.send("/start"), "工具")
        self.click(children, "开启")
        menu.enabled = False
        menu.save()
        self.assertIn("已失效", self.send(self.ADDRESS)["text"])
        self.assertIn("已失效", self.click(children, "开启")["text"])
        self.assertFalse(TronSubscription.objects.exists())

    def test_threshold_shortcut_only_accepts_threshold_steps(self):
        self.assertIsNotNone(parse_subscription_callback("mth:1:energy:1"))
        self.assertIsNone(parse_subscription_callback("mth:1:delete:1"))
        self.assertIsNone(parse_subscription_callback("mth:1:confirm:" + "a" * 32))
        self.assertIsNone(parse_subscription_callback("xyz:1:manage:1"))
        self.assertEqual(parse_subscription_callback("mon:1:manage:1").module, "tron_monitor")


class MonitorShortcutMigrationTests(TransactionTestCase):
    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_old_menu_draft_survives_upgrade_and_new_shortcuts_prevent_downgrade(self):
        self.addCleanup(self.restore_schema)
        previous = [("botcore", "0040_merge_button_notifications")]
        target = [("botcore", "0041_monitor_button_shortcuts")]
        old = MigrationExecutor(connection).migrate(previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="旧菜单")
        button = old.get_model("botcore", "TelegramBotButton").objects.create(
            bot=bot, module="tron_monitor", text="地址监控",
        )
        old.get_model("botcore", "TronSubscriptionDraft").objects.create(
            bot=bot, button=button, telegram_bot_id=11, telegram_user_id=22,
            action="resource", expires_at=timezone.now() + timedelta(minutes=10),
        )
        current = MigrationExecutor(connection).migrate(target).apps
        self.assertEqual(MigrationExecutor(connection).migration_plan(target), [])
        draft = current.get_model("botcore", "TronSubscriptionDraft").objects.get()
        self.assertEqual((draft.button_module, draft.action), ("tron_monitor", "resource"))
        buttons = current.get_model("botcore", "TelegramBotButton").objects
        buttons.update(module="tron_resource", enabled=False)
        with self.assertRaisesRegex(IrreversibleError, "直达按钮"):
            MigrationExecutor(connection).migrate(previous)
        buttons.update(module="tron_monitor")
        draft.button_module = "tron_resource"
        draft.save()
        with self.assertRaisesRegex(IrreversibleError, "草稿过期"):
            MigrationExecutor(connection).migrate(previous)
        draft.delete()
        MigrationExecutor(connection).migrate(previous)
        self.assertEqual(old.get_model("botcore", "TelegramBotButton").objects.get().text, "地址监控")
