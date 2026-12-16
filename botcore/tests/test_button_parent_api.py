"""按钮上级、布局隔离与克隆后的层级关系。"""

from urllib.parse import urlencode

from rest_framework.test import APITestCase

from botcore.models import TelegramBot, TelegramBotButton


class ButtonParentApiTests(APITestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="菜单机器人")

    def post_button(self, **fields):
        return self.client.post("/api/bot-buttons/", {
            "bot": self.bot.pk, "text": "入口", "module": "menu", **fields,
        }, format="json")

    def test_legacy_root_and_versioned_edits_preserve_or_clear_parent(self):
        root = self.post_button(module="welcome", placement="keyboard")
        self.assertEqual(root.status_code, 201)
        self.assertEqual((root.data["parent"], root.data["parent_text"]), (None, "/start"))
        parent_id = root.data["id"]
        child = self.post_button(text="更多", parent=parent_id, parent_text="客户端旧名称")
        self.assertEqual(child.status_code, 201)
        self.assertEqual((child.data["parent"], child.data["parent_text"]), (parent_id, "入口"))
        self.assertEqual(child.data["module"], "menu")

        path = f"/api/bot-buttons/{child.data['id']}/"
        query = urlencode({"bot": self.bot.pk, "expected_updated_at": child.data["updated_at"]})
        scoped = f"{path}?{query}"
        renamed = self.client.patch(scoped, {"text": "更多选项"}, format="json")
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.data["parent"], parent_id)
        self.assertEqual(self.client.patch(scoped, {"parent": None}, format="json").status_code, 409)
        self.assertEqual(self.client.patch(
            f"/api/bot-buttons/{parent_id}/", {"text": "新入口"}, format="json",
        ).status_code, 200)
        listed = self.client.get("/api/bot-buttons/", {"bot": self.bot.pk, "placement": "inline"})
        self.assertEqual(listed.data["results"][0]["parent_text"], "新入口")
        self.assertEqual(self.client.get(path).data["parent_text"], "新入口")

        detached = self.client.patch(path, {"parent": None}, format="json")
        self.assertEqual(detached.status_code, 200)
        self.assertEqual((detached.data["parent"], detached.data["parent_text"]), (None, "/start"))
        self.assertIsNone(self.bot.buttons.get(pk=child.data["id"]).parent_id)

    def test_every_module_can_have_children(self):
        for row, module in enumerate(TelegramBotButton.Module, start=1):
            with self.subTest(module=module):
                preset = self.bot.button_presets.create(text=module.label) if module == "preset" else None
                parent = self.bot.buttons.create(text=module.label, module=module, row=row, preset=preset)
                created = self.post_button(parent=parent.pk, module="user_id")
                self.assertEqual(created.status_code, 201)
                self.assertEqual(created.data["parent"], parent.pk)

    def test_saved_preset_can_move_with_deep_children_and_be_cloned(self):
        # 先保存各自独立的入口，再按从下到上的顺序逐段挂接。
        modules = ["menu", "profile", "tron_monitor", "tron_price_888", "price_888_mine", "orders"]
        saved = []
        for row, module in enumerate(modules, start=1):
            response = self.post_button(text=f"入口 {row}", module=module, row=row)
            self.assertEqual(response.status_code, 201)
            saved.append(response.data)
        for child, parent in zip(reversed(saved[1:]), reversed(saved[:-1]), strict=True):
            query = urlencode({"bot": self.bot.pk, "expected_updated_at": child["updated_at"]})
            response = self.client.patch(
                f"/api/bot-buttons/{child['id']}/?{query}", {"parent": parent["id"]}, format="json",
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["parent_text"], parent["text"])
        # 末端不能反过来当作根入口的上级，拒绝后整棵树保持不变。
        invalid = self.client.patch(
            f"/api/bot-buttons/{saved[0]['id']}/", {"parent": saved[-1]["id"]}, format="json",
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("parent", invalid.data)
        response = self.client.post(f"/api/bots/{self.bot.pk}/clone/", {}, format="json")
        self.assertEqual(response.status_code, 201)
        for bot_id in (self.bot.pk, response.data["id"]):
            rows = list(TelegramBotButton.objects.filter(bot_id=bot_id).order_by("row"))
            self.assertEqual([row.module for row in rows], modules)
            self.assertEqual([row.parent_id for row in rows], [None, *(row.pk for row in rows[:-1])])

    def test_moving_a_leaf_requires_a_valid_parent_in_the_new_bot(self):
        other = TelegramBot.objects.create(name="新机器人")
        old_root = self.bot.buttons.create(text="旧入口", module="profile")
        new_root = other.buttons.create(text="新入口", module="menu")
        leaf = self.bot.buttons.create(text="下级", module="orders", parent=old_root)
        path = f"/api/bot-buttons/{leaf.pk}/"
        invalid = self.client.patch(path, {"bot": other.pk}, format="json")
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("parent", invalid.data)
        leaf.refresh_from_db()
        self.assertEqual((leaf.bot, leaf.parent), (self.bot, old_root))
        moved = self.client.patch(path, {"bot": other.pk, "parent": new_root.pk}, format="json")
        self.assertEqual(moved.status_code, 200)
        self.assertEqual((moved.data["bot"], moved.data["parent_text"]), (other.pk, new_root.text))
        self.assertEqual(self.client.delete(f"/api/bot-buttons/{old_root.pk}/").status_code, 204)

    def test_invalid_ancestors_are_rejected_without_changing_the_tree(self):
        other = TelegramBot.objects.create(name="另一台机器人")
        foreign = other.buttons.create(text="其他入口", module="welcome")
        link = self.bot.buttons.create(text="帮助", url="https://example.com/", placement="keyboard")
        root = self.bot.buttons.create(text="一级", module="menu")
        child = self.bot.buttons.create(text="二级", module="profile", parent=root)
        leaf = self.bot.buttons.create(text="三级", module="shop", parent=child)
        for parent in (foreign.pk, link.pk, 0, 2**63, root.pk + 0.5, leaf.pk + 1):
            with self.subTest(parent=parent):
                invalid = self.post_button(parent=parent, row=2)
                self.assertEqual(invalid.status_code, 400)
                self.assertIn("parent", invalid.data)
        for parent in (root.pk, leaf.pk, foreign.pk, link.pk):
            with self.subTest(parent=parent):
                rejected = self.client.patch(
                    f"/api/bot-buttons/{root.pk}/", {"parent": parent, "row": 2}, format="json",
                )
                self.assertEqual(rejected.status_code, 400)
                self.assertIn("parent", rejected.data)
        root.refresh_from_db()
        self.assertEqual((root.parent_id, root.row, self.bot.buttons.count()), (None, 1, 4))

    def test_protects_parent_with_disabled_child_but_allows_deleting_whole_bot(self):
        other = TelegramBot.objects.create(name="另一台机器人")
        root = self.bot.buttons.create(text="入口", module="menu")
        child = self.bot.buttons.create(text="子按钮", module="welcome", parent=root, enabled=False)
        path = f"/api/bot-buttons/{root.pk}/"
        for changes in ({"bot": other.pk}, {"module": "", "url": "https://example.com/"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.client.patch(path, changes, format="json").status_code, 400)
        moved = self.client.patch(f"/api/bot-buttons/{child.pk}/", {"bot": other.pk}, format="json")
        self.assertEqual(moved.status_code, 400)
        self.assertEqual(self.client.delete(path).status_code, 400)
        root.refresh_from_db()
        child.refresh_from_db()
        self.assertEqual((root.bot_id, root.module, child.parent_id), (self.bot.pk, "menu", root.pk))
        self.assertEqual(self.client.delete(f"/api/bots/{self.bot.pk}/").status_code, 204)
        self.assertFalse(TelegramBotButton.objects.filter(pk__in=[root.pk, child.pk]).exists())

    def test_slots_are_local_to_parent_but_enabled_keyboard_text_is_global_to_bot(self):
        first = self.bot.buttons.create(text="甲", module="menu")
        second = self.bot.buttons.create(text="乙", module="menu", position=2)
        for parent in (first, second):
            self.assertEqual(self.post_button(parent=parent.pk).status_code, 201)
        for parent in (None, first.pk):
            conflict = self.post_button(parent=parent, enabled=False)
            self.assertEqual(conflict.status_code, 400)
            self.assertIn("position", conflict.data)
        key = self.post_button(parent=first.pk, placement="keyboard")
        self.assertEqual(key.status_code, 201)
        duplicate = self.post_button(parent=second.pk, placement="keyboard")
        self.assertEqual(duplicate.status_code, 400)
        self.assertIn("text", duplicate.data)
        self.assertEqual(self.post_button(parent=second.pk, placement="keyboard", enabled=False).status_code, 201)

    def test_back_label_is_reserved_only_for_nested_keyboards(self):
        root = self.bot.buttons.create(text="一级", module="menu")
        label = TelegramBotButton.BACK_TEXT
        self.assertEqual(self.post_button(text=label, parent=root.pk).status_code, 201)
        keyboard = self.post_button(text=label, placement="keyboard")
        self.assertEqual(keyboard.status_code, 201)
        path = f"/api/bot-buttons/{keyboard.data['id']}/"
        rejected = self.client.patch(path, {"parent": root.pk}, format="json")
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("text", rejected.data)
        self.assertIsNone(self.bot.buttons.get(pk=keyboard.data["id"]).parent_id)

    def test_clone_remaps_all_levels_even_when_child_was_created_before_parent(self):
        leaf = self.bot.buttons.create(text="帮助", url="https://example.com/", enabled=False)
        middle = self.bot.buttons.create(text="更多", module="profile", placement="keyboard")
        root = self.bot.buttons.create(text="菜单", module="menu", row=2)
        for button, parent in ((leaf, middle), (middle, root)):
            moved = self.client.patch(f"/api/bot-buttons/{button.pk}/", {"parent": parent.pk}, format="json")
            self.assertEqual(moved.status_code, 200)
            self.assertEqual((moved.data["parent"], moved.data["parent_text"]), (parent.pk, parent.text))
        # 同名入口和重复坐标不能用于推断副本中的上级。
        other = self.bot.buttons.create(text=root.text, module="menu")
        self.bot.buttons.create(text="订单", module="orders", parent=other, placement="keyboard")

        response = self.client.post(f"/api/bots/{self.bot.pk}/clone/", {}, format="json")
        self.assertEqual(response.status_code, 201)
        clone = TelegramBot.objects.get(pk=response.data["id"])
        self.assertEqual(clone.buttons.count(), 5)
        copied_root = clone.buttons.get(parent=None, row=2)
        copied_middle = clone.buttons.get(parent=copied_root)
        self.assertEqual((copied_middle.module, copied_middle.placement), ("profile", "keyboard"))
        copied_leaf = clone.buttons.get(parent=copied_middle)
        self.assertEqual((copied_leaf.url, copied_leaf.enabled), (leaf.url, False))
        self.assertEqual(clone.buttons.get(module="orders").parent, clone.buttons.get(parent=None, row=1))
        self.assertEqual(self.bot.buttons.get(pk=leaf.pk).parent_id, middle.pk)
