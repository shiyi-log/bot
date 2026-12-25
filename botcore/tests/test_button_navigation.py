"""多级键盘在真实更新处理链中的投递、降级和重放。"""

from itertools import count
from unittest.mock import Mock

from django.test import TestCase

from botcore.bot.transport import TelegramReplyRejected, TelegramTransport
from botcore.bot.updates import handle_update
from botcore.models import (
    PrivateSupportTask, TelegramBot, TelegramBotButton, TelegramModuleClone, TelegramUpdateReceipt,
    TronSubscriptionDraft,
)


class MenuNavigationTests(TestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="导航", enabled=True, telegram_id=901, welcome_message="首页")
        self.transport = Mock(spec=TelegramTransport)
        self.transport.telegram_bot_id = self.bot.telegram_id
        self.numbers = count(1)

    def button(self, text, parent=None, module="menu", placement="keyboard", **fields):
        return self.bot.buttons.create(text=text, parent=parent, module=module, placement=placement, **fields)

    def update(self, text, user=42, **fields):
        number = next(self.numbers)
        return {"update_id": number, "message": {
            "message_id": number, "from": {"id": user}, "chat": {"id": user, "type": "private"},
            "text": text, **fields,
        }}

    def send(self, update):
        self.transport.reset_mock()
        handle_update(update, self.transport, self.bot)
        replies = [item.kwargs for item in self.transport.send_message.call_args_list]
        for reply in replies:
            self.assertNotIn("keyboard_parent_id", reply)
        return replies

    def press(self, text, **fields):
        reply, = self.send(self.update(text, **fields))
        return reply

    def click(self, data, group=False):
        number = next(self.numbers)
        chat = {"id": -77, "type": "group"} if group else {"id": 42, "type": "private"}
        return self.send({"update_id": number, "callback_query": {
            "id": f"cb-{number}", "from": {"id": 42}, "data": data, "message": {"chat": chat},
        }})

    def keys(self, reply):
        return [key["text"] for row in reply["reply_markup"]["keyboard"] for key in row]

    def callback(self, reply, text):
        rows = reply["reply_markup"]["inline_keyboard"]
        data, = [key["callback_data"] for row in rows for key in row if key["text"] == text]
        return data

    def test_preset_callback_keeps_link_and_children_on_entry_and_return(self):
        preset = self.bot.button_presets.create(
            text="帮助", callback_text="欢迎使用{content}", url="https://example.org/help",
        )
        parent = self.button(
            preset.text, placement="inline", module="preset", preset=preset,
            callback_text=preset.callback_text, url=preset.url,
        )
        child = self.button("常见问题", parent, placement="inline")
        self.button("更多", child, placement="inline")
        direct = self.button("旧链接", placement="inline", module="", url="https://example.org/", position=2)
        root = self.press("/start")
        data = self.callback(root, parent.text)
        self.assertEqual(data, f"module:{parent.pk}:preset")
        self.assertEqual(root["reply_markup"]["inline_keyboard"][0][1], {"text": direct.text, "url": direct.url})
        for group in (False, True):
            with self.subTest(group=group):
                home, = self.click(data, group)
                self.assertEqual(home["text"], "欢迎使用帮助")
                self.assertEqual(home["reply_markup"]["inline_keyboard"][0], [
                    {"text": "打开链接", "url": parent.url},
                ])
                inner, = self.click(self.callback(home, child.text), group)
                restored, = self.click(self.callback(inner, TelegramBotButton.BACK_TEXT), group)
                self.assertEqual(restored, home)
        parent.enabled = False
        parent.save(update_fields=["enabled"])
        self.assertIn("失效", self.click(data)[0]["text"])
        self.assertIn("失效", self.click(self.callback(home, child.text))[0]["text"])

    def test_preset_keyboard_retries_saved_reply_then_uses_latest_button_copy(self):
        preset = self.bot.button_presets.create(text="客服")
        button = self.button(
            preset.text, module="preset", preset=preset, callback_text="请阅读说明", url="https://example.org/docs",
        )
        self.press("/start")
        update = self.update(button.text)
        self.transport.send_message.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.send(update)
        self.bot.buttons.filter(pk=button.pk).update(callback_text="", url="")
        self.transport.send_message.side_effect = None
        reply, = self.send(update)
        self.assertEqual(reply["text"], button.callback_text)
        self.assertEqual(reply["reply_markup"], {"inline_keyboard": [[{"text": "打开链接", "url": button.url}]]})
        self.assertEqual(self.send(update), [])
        latest = self.press(button.text)
        self.assertEqual(latest["text"], button.text)
        self.assertIsNone(latest["reply_markup"])

    def test_preset_with_link_keeps_bottom_keyboard_separate_and_returns_to_parent(self):
        preset = self.bot.button_presets.create(text="指南", url="https://example.org/guide")
        parent = self.button(preset.text, module="preset", preset=preset, url=preset.url)
        child = self.button("工具", parent)
        self.button("更多", child)
        self.press("/start")
        reply, keyboard = self.send(self.update(parent.text))
        self.assertEqual(reply["text"], parent.text)
        self.assertEqual(reply["reply_markup"]["inline_keyboard"][0][0]["url"], parent.url)
        self.assertEqual(self.keys(keyboard), [child.text, TelegramBotButton.BACK_TEXT])
        self.press(child.text)
        self.assertEqual(self.send(self.update(TelegramBotButton.BACK_TEXT)), [reply, keyboard])

    def test_six_level_keyboard_follows_direct_parent_in_both_directions(self):
        menus = []
        for level in range(1, 6):
            menus.append(self.button(f"菜单 {level}", menus[-1] if menus else None))
        leaf = self.button("使用说明", menus[-1], module="", url="https://example.com/help")
        back = TelegramBotButton.BACK_TEXT

        self.assertEqual(self.keys(self.press("/start")), [menus[0].text])
        for parent, child in zip(menus, [*menus[1:], leaf], strict=True):
            self.assertEqual(self.keys(self.press(parent.text)), [child.text, back])
            self.assertEqual(self.bot.users.get().keyboard_parent_id, parent.pk)
        self.assertEqual(self.press(leaf.text)["text"], leaf.url)
        for menu in reversed(menus[1:]):
            self.assertEqual(self.keys(self.press(back)), [menu.text, back])
            self.assertEqual(self.bot.users.get().keyboard_parent_id, menu.parent_id)
        self.assertEqual(self.keys(self.press(back)), [menus[0].text])
        self.assertIsNone(self.bot.users.get().keyboard_parent_id)

    def test_deep_inline_returns_through_mixed_menus_and_rechecks_ancestors(self):
        first = self.button("菜单 1", placement="inline")
        second = self.button("菜单 2", first, placement="inline")
        third = self.button("菜单 3", second)
        fourth = self.button("菜单 4", third, placement="inline")
        fifth = self.button("菜单 5", fourth, placement="inline")
        leaf = self.button("菜单 6", fifth)
        back = TelegramBotButton.BACK_TEXT

        def inline(reply, target):
            rows = reply["reply_markup"]["inline_keyboard"]
            self.assertEqual(rows[0][0]["text"], target.text)
            return rows[0][0]["callback_data"]

        menu, = self.click(inline(self.press("/start"), first))
        keyboard, = self.click(inline(menu, second))
        self.assertEqual(self.keys(keyboard), [third.text, back])
        inner, = self.click(inline(self.press(third.text), fourth))
        callback = inline(inner, fifth)
        keyboard, = self.click(callback)
        self.assertEqual(self.keys(keyboard), [leaf.text, back])

        # 返回纯消息菜单时，之前最近一层底部键盘也应恢复。
        restored, keyboard = self.send(self.update(back))
        self.assertEqual(restored["reply_markup"], inner["reply_markup"])
        self.assertEqual(self.keys(keyboard), [third.text, back])
        self.assertEqual(self.bot.users.get().keyboard_parent_id, second.pk)
        parent, = self.click(restored["reply_markup"]["inline_keyboard"][-1][0]["callback_data"])
        self.assertEqual(inline(parent, fourth), f"child:{third.pk}:{fourth.pk}:menu")

        self.click(callback)
        first.enabled = False
        first.save(update_fields=["enabled"])
        self.assertIn("失效", self.click(callback)[0]["text"])
        stale = self.press(leaf.text)
        self.assertIn("失效", stale["text"])
        self.assertEqual(stale["reply_markup"], {"remove_keyboard": True})
        self.assertIsNone(self.bot.users.get().keyboard_parent_id)

    def test_nested_keyboard_is_per_user_and_returns_one_level_or_directly_home(self):
        first = self.button("工具", callback_text="请选择工具")
        second = self.button("查询", first, callback_text="打开{content}")
        third = self.button("文档", second, module="", url="https://example.com/help")
        back = TelegramBotButton.BACK_TEXT
        self.assertEqual(self.keys(self.press("/start")), [first.text])
        self.assertIn("失效", self.press(third.text)["text"])
        reply = self.press(first.text)
        self.assertEqual(reply["text"], "请选择工具")
        self.assertEqual(self.keys(reply), [second.text, back])
        self.press("/start", user=43)
        self.assertIn("失效", self.press(second.text, user=43)["text"])
        reply = self.press(second.text)
        self.assertEqual(reply["text"], "打开查询")
        self.assertEqual(self.keys(reply), [third.text, back])
        self.assertEqual(self.press(third.text)["text"], third.url)
        self.assertEqual(self.keys(self.press(back)), [second.text, back])
        self.assertEqual(self.keys(self.press(back)), [first.text])
        self.press(first.text)
        self.press(second.text)
        self.assertEqual(self.keys(self.press("/start")), [first.text])
        self.assertFalse(self.bot.users.filter(keyboard_parent_id__isnull=False).exists())
        self.assertFalse(PrivateSupportTask.objects.exists())

    def test_hot_refresh_and_id_sharing_keep_current_branch_until_ancestor_is_disabled(self):
        parent = self.button("查询工具")
        child = self.button("查用户", parent, module="user_id")
        self.press("/start")
        self.press(parent.text)
        query = self.press(child.text)
        request = query["reply_markup"]["keyboard"][0][0]["request_users"]
        child.text = "用户 ID"
        child.save()
        shared = self.press("", users_shared={"request_id": request["request_id"], "users": [{"user_id": 43}]})
        self.assertIn("43", shared["text"])
        self.assertEqual(self.keys(shared), [child.text, TelegramBotButton.BACK_TEXT])
        child.text = "再查用户"
        child.save()
        self.assertEqual(self.keys(self.press("/id")), [child.text, TelegramBotButton.BACK_TEXT])
        parent.enabled = False
        parent.save()
        stale = self.press(child.text)
        self.assertIn("失效", stale["text"])
        self.assertEqual(stale["reply_markup"], {"remove_keyboard": True})
        self.assertIsNone(self.bot.users.get().keyboard_parent_id)

    def test_replay_commits_the_sent_level_only_after_success(self):
        parent = self.button("工具")
        child = self.button("文档", parent)
        self.press("/start")
        self.transport.send_message.side_effect = TelegramReplyRejected(403)
        self.assertEqual(handle_update(self.update(parent.text), self.transport, self.bot).replies_sent, 0)
        self.assertIsNone(self.bot.users.get().keyboard_parent_id)
        update = self.update(parent.text)
        self.transport.send_message.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.send(update)
        self.assertIsNone(self.bot.users.get().keyboard_parent_id)
        pending, = TelegramUpdateReceipt.objects.get(update_id=update["update_id"]).pending_replies
        self.assertEqual(pending["keyboard_parent_id"], parent.pk)
        child.text = "新文档"
        child.save()
        self.transport.send_message.side_effect = None
        reply, = self.send(update)
        self.assertEqual(self.keys(reply)[0], "文档")
        self.assertEqual(self.bot.users.get().keyboard_parent_id, parent.pk)
        self.assertEqual(self.send(update), [])
        self.assertEqual(self.keys(self.press("/id"))[0], "新文档")

    def test_inline_parent_and_keyboard_children_return_to_the_inline_home(self):
        parent = self.button("分类", placement="inline")
        child = self.button("二级", parent)
        self.button("三级", child, placement="inline")
        root = self.press("/start")["reply_markup"]
        reply, = self.click(root["inline_keyboard"][0][0]["callback_data"])
        self.assertEqual(self.keys(reply)[0], child.text)
        inline = self.press(child.text)["reply_markup"]["inline_keyboard"]
        back, = self.click(inline[-1][0]["callback_data"])
        self.assertEqual(self.keys(back)[0], child.text)
        home, hide = self.send(self.update(TelegramBotButton.BACK_TEXT))
        self.assertEqual(home["reply_markup"], root)
        self.assertEqual(hide["reply_markup"], {"remove_keyboard": True})
        self.assertIsNone(self.bot.users.get().keyboard_parent_id)
        self.click(root["inline_keyboard"][0][0]["callback_data"])
        home, hide = self.send(self.update("/start"))
        self.assertEqual(home["reply_markup"], root)
        self.assertEqual(hide["reply_markup"], {"remove_keyboard": True})

    def test_stale_inline_callback_cannot_open_moved_button_or_disabled_branch(self):
        parent = self.button("功能", placement="inline")
        other = self.button("其它", placement="inline", position=2)
        child = self.button("链接", parent, placement="inline")
        self.button("资源", child, placement="inline", module="", url="https://example.com")
        root, = self.click(f"module:{parent.pk}:menu")
        data = root["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        self.assertLessEqual(len(data.encode()), 64)
        self.assertIn("失效", self.click(f"module:{child.pk}:menu")[0]["text"])
        self.assertEqual(self.click(data)[0]["text"], child.text)
        parent.enabled = False
        parent.save()
        self.assertIn("失效", self.click(data)[0]["text"])
        child.parent = other
        child.save()
        self.assertIn("失效", self.click(data)[0]["text"])

    def test_group_never_inherits_private_children_or_bottom_keyboard(self):
        parent = self.button("分类", placement="inline")
        self.button("个人", parent, module="profile", placement="inline")
        self.button("介绍", parent, placement="inline", module="", url="https://example.com", position=2)
        self.button("底部", parent)
        reply, = self.click(f"module:{parent.pk}:menu", group=True)
        rows = reply["reply_markup"]["inline_keyboard"]
        self.assertEqual([key["text"] for row in rows for key in row], ["介绍", TelegramBotButton.BACK_TEXT])
        self.assertFalse(self.bot.users.exists())

    def test_business_submenu_is_preserved_alongside_configured_children(self):
        parent = self.button("账户", module="profile")
        self.button("疑问", parent, placement="inline")
        self.button("帮助", parent)
        self.press("/start")
        profile, keyboard = self.send(self.update(parent.text))
        rows = profile["reply_markup"]["inline_keyboard"]
        self.assertIn("充值", [key["text"] for row in rows for key in row])
        self.assertEqual(rows[-2][0]["text"], "疑问")
        self.assertEqual(self.keys(keyboard), ["帮助", TelegramBotButton.BACK_TEXT])
        self.assertEqual(self.keys(self.press(TelegramBotButton.BACK_TEXT)), [parent.text])

    def test_builtin_returns_restore_only_their_own_configured_children(self):
        for index, (module, action, back) in enumerate((
            ("profile", "我的钱包", "返回个人中心"),
            ("shop", "商品列表", "返回商城"),
            ("shop", "我的订单", "返回商城"),
            ("tron_price_888", "📊 地板价", "🔙 返回"),
        ), 1):
            with self.subTest(module=module, action=action):
                parent = self.button(f"入口 {index}", module=module, placement="inline", row=index)
                child = self.button("更多", parent, placement="inline")
                home, = self.click(f"module:{parent.pk}:{module}")
                inner, = self.click(self.callback(home, action))
                rows = inner["reply_markup"]["inline_keyboard"]
                self.assertNotIn(child.text, [key["text"] for row in rows for key in row])
                restored, = self.click(self.callback(inner, back))
                self.assertEqual(restored["reply_markup"], home["reply_markup"])

    def test_nested_and_standalone_price_menus_keep_separate_children(self):
        monitor = self.button("监控", module="tron_monitor", placement="inline")
        shortcut = self.button("独立行情", monitor, module="tron_price_888", placement="inline")
        child = self.button("帮助", shortcut, placement="inline")
        home, = self.click(f"module:{monitor.pk}:tron_monitor")
        nested, = self.click(self.callback(home, "888价格监听"))
        floor, = self.click(self.callback(nested, "📊 地板价"))
        restored, = self.click(self.callback(floor, "🔙 返回"))
        self.assertEqual(restored["reply_markup"], nested["reply_markup"])
        monitor_home, = self.click(self.callback(restored, TelegramBotButton.BACK_TEXT))
        self.assertEqual(monitor_home["reply_markup"], home["reply_markup"])
        standalone, = self.click(self.callback(monitor_home, shortcut.text))
        self.assertEqual(self.callback(standalone, child.text), f"child:{shortcut.pk}:{child.pk}:menu")
        floor, = self.click(self.callback(standalone, "📊 地板价"))
        child.text = "最新帮助"
        child.save()
        latest, = self.click(self.callback(floor, "🔙 返回"))
        self.assertEqual(self.callback(latest, child.text), f"child:{shortcut.pk}:{child.pk}:menu")

    def test_return_from_configured_child_restores_preset_with_current_layout(self):
        self.bot.clone_enabled = True
        self.bot.save(update_fields=["clone_enabled"])
        for index, module in enumerate(("profile", "shop", "tron_monitor", "tron_price_888", "clone"), 1):
            with self.subTest(module=module):
                parent = self.button(f"入口 {index}", module=module, placement="inline", row=index)
                child = self.button(f"下级 {index}", parent, placement="inline")
                self.button("说明", child, placement="inline")
                home, = self.click(f"module:{parent.pk}:{module}")
                inner, = self.click(self.callback(home, child.text))
                restored, = self.click(self.callback(inner, TelegramBotButton.BACK_TEXT))
                self.assertEqual(restored["reply_markup"], home["reply_markup"])
        self.assertFalse(TelegramModuleClone.objects.exists())

    def test_return_to_input_button_does_not_restart_the_draft(self):
        parent = self.button("转账监听", module="tron_transfer", placement="inline")
        child = self.button("帮助", parent, placement="inline")
        self.button("说明", child, placement="inline")
        home, = self.click(f"module:{parent.pk}:tron_transfer")
        self.assertTrue(TronSubscriptionDraft.objects.exists())
        inner, = self.click(self.callback(home, child.text))
        restored, = self.click(self.callback(inner, TelegramBotButton.BACK_TEXT))
        self.assertEqual(restored["reply_markup"], home["reply_markup"])
        self.assertFalse(TronSubscriptionDraft.objects.exists())

    def test_mixed_id_children_keep_the_native_selector_with_one_keyboard(self):
        parent = self.button("选用户", module="user_id")
        child = self.button("更多", parent)
        self.button("说明", parent, placement="inline")
        self.press("/start")
        keyboard, inline = self.send(self.update(parent.text))
        self.assertIn("request_users", keyboard["reply_markup"]["keyboard"][0][0])
        self.assertEqual(self.keys(keyboard)[1:], [child.text, TelegramBotButton.BACK_TEXT])
        self.assertEqual(inline["reply_markup"]["inline_keyboard"][0][0]["text"], "说明")
        self.assertEqual(self.bot.users.get().keyboard_parent_id, parent.pk)

    def test_timeout_on_second_message_does_not_repeat_the_business_reply(self):
        parent = self.button("个人", module="profile")
        self.button("更多", parent)
        self.press("/start")
        update = self.update(parent.text)
        self.transport.send_message.side_effect = [None, TimeoutError]
        with self.assertRaises(TimeoutError):
            self.send(update)
        self.assertIsNone(self.bot.users.get().keyboard_parent_id)
        self.transport.send_message.side_effect = None
        keyboard, = self.send(update)
        self.assertEqual(self.keys(keyboard), ["更多", TelegramBotButton.BACK_TEXT])
        self.assertEqual(self.bot.users.get().keyboard_parent_id, parent.pk)

    def test_disabled_welcome_entry_does_not_attach_children(self):
        parent = self.button("欢迎", module="welcome", placement="inline")
        self.button("更多", parent)
        self.bot.welcome_enabled = False
        self.bot.save(update_fields=["welcome_enabled"])
        reply, = self.click(f"module:{parent.pk}:welcome")
        self.assertIn("停用", reply["text"])
        self.assertIsNone(reply["reply_markup"])

    def test_back_to_root_does_not_reveal_disabled_per_bot_welcome(self):
        parent = self.button("工具")
        self.button("说明", parent)
        self.press("/start")
        self.press(parent.text)
        self.bot.welcome_enabled = False
        self.bot.save(update_fields=["welcome_enabled"])
        root = self.press(TelegramBotButton.BACK_TEXT)
        self.assertEqual(root["text"], "主菜单")
        self.assertEqual(self.keys(root), [parent.text])
        self.assertIsNone(self.bot.users.get().keyboard_parent_id)
