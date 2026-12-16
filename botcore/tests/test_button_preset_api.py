"""可复用入口的保存、放置、跨机器人隔离和克隆。"""

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import OperationalError, connection, connections
from django.db.models.deletion import RestrictedError
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from rest_framework.exceptions import ValidationError as ApiValidationError
from rest_framework.test import APITestCase

from botcore.api.bot.serializers import TelegramBotButtonSerializer
from botcore.api.operator_access import OPERATOR_GROUP, READ_ONLY_GROUP
from botcore.bot.admin_operations import save_button_preset
from botcore.models import TelegramBot, TelegramBotButton, TelegramBotButtonPreset


class ButtonPresetApiTests(APITestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="菜单")
        self.other = TelegramBot.objects.create(name="菜单")
        self.url = reverse("telegram-bot-button-preset-list")
        self.link = "https://example.org/guide"

    def save_preset(self, **fields):
        return self.client.post(self.url, {"bot": self.bot.pk, "text": "说明", **fields}, format="json")

    def place(self, **fields):
        return self.client.post("/api/bot-buttons/", {
            "bot": self.bot.pk, "module": "preset", **fields,
        }, format="json")

    def test_idempotent_save_keeps_the_menu_unchanged_and_rejects_name_conflicts(self):
        self.assertEqual(self.url, "/api/button-presets/")
        created = self.save_preset(text="  说明 ", callback_text=" 详情\n{content} ", url=self.link)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json(), {
            "id": self.bot.button_presets.get().pk, "bot": self.bot.pk, "text": "说明",
            "callback_text": "详情\n{content}", "url": self.link,
        })
        repeated = self.save_preset(callback_text="详情\n{content}", url=self.link)
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(repeated.json(), created.json())
        for changed in ({"url": ""}, {"callback_text": "其他文案"}):
            rejected = self.save_preset(**{"callback_text": "详情\n{content}", "url": self.link, **changed})
            self.assertEqual(rejected.status_code, 400)
            self.assertIn("text", rejected.json())
        self.assertEqual(self.bot.button_presets.count(), 1)
        self.assertEqual(self.bot.button_presets.get().url, self.link)
        self.assertFalse(self.bot.buttons.exists())
        self.assertEqual(self.client.get(f"/api/bots/{self.bot.pk}/").json()["button_count"], 0)

    def test_paginated_list_requires_a_single_owner_and_allows_empty_optional_fields(self):
        first = self.save_preset()
        self.assertEqual(first.status_code, 201)
        self.assertEqual((first.data["callback_text"], first.data["url"]), ("", ""))
        self.assertEqual(self.save_preset(bot=self.other.pk).status_code, 201)
        second = self.save_preset(text="访问", url=self.link)
        third = self.save_preset(text="公告", callback_text="更新")
        self.assertEqual((second.status_code, third.status_code), (201, 201))
        for query in ({}, {"bot": ""}, {"bot": 0}, {"bot": 2**63}, {"bot": [self.bot.pk, self.other.pk]}):
            invalid = self.client.get(self.url, query)
            self.assertEqual(invalid.status_code, 400)
            self.assertIn("bot", invalid.json())
        page = self.client.get(self.url, {"bot": self.bot.pk, "page_size": 2}).json()
        self.assertEqual(page["count"], 3)
        self.assertEqual(page["results"], [first.json(), second.json()])
        self.assertEqual(self.client.get(page["next"]).json()["results"], [third.json()])

    def test_invalid_preset_fields_leave_no_rows(self):
        for key, value in (
            ("text", " "), ("text", "行\n行"), ("text", "长" * 65), ("url", "无效网址"),
            ("url", "ftp://example.org/"), ("url", self.link + "a" * 500),
            ("callback_text", "😀" * 2048 + "1"), ("callback_text", "{content}{content}"),
            ("bot", self.other.pk + 1), ("bot", self.bot.pk + 0.5), ("bot", 2**63),
        ):
            with self.subTest(key=key):
                invalid = self.save_preset(**{key: value})
                self.assertEqual(invalid.status_code, 400)
                self.assertIn(key, invalid.json())
        self.assertFalse(TelegramBotButtonPreset.objects.exists())
        self.assertEqual(self.save_preset(text="长" * 64, callback_text="😀" * 2048).status_code, 201)

    @override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
    def test_list_and_creation_follow_button_permissions(self):
        query = {"bot": self.bot.pk}
        self.assertEqual(self.client.get(self.url, query).status_code, 401)
        self.assertEqual(self.save_preset().status_code, 401)
        user = get_user_model().objects.create_user("测试运营")
        self.client.force_login(user)
        user.groups.add(Group.objects.get(name=READ_ONLY_GROUP))
        self.assertEqual(self.client.get(self.url, query).status_code, 403)
        self.assertEqual(self.save_preset().status_code, 403)
        self.assertFalse(self.bot.button_presets.exists())
        user.groups.add(Group.objects.get(name=OPERATOR_GROUP))
        self.assertEqual(self.client.get(self.url, query).status_code, 200)
        self.assertEqual(self.save_preset().status_code, 201)
        self.assertEqual(self.client.delete(self.url).status_code, 405)

    def test_placement_defaults_overrides_and_reselection(self):
        preset = self.bot.button_presets.create(text="指引", callback_text="说明", url=self.link)
        first = self.place(preset=preset.pk)
        self.assertEqual(first.status_code, 201)
        self.assertEqual((first.data["text"], first.data["callback_text"], first.data["url"]), (
            preset.text, preset.callback_text, preset.url,
        ))
        self.assertEqual((first.data["preset"], first.data["submenu_presets"]), (preset.pk, {}))
        second = self.place(
            preset=preset.pk, text="下级", callback_text="", url="", placement="keyboard", parent=first.data["id"],
        )
        self.assertEqual(second.status_code, 201)
        path = f"/api/bot-buttons/{second.data['id']}/"
        updated = self.client.patch(path, {"enabled": False, "preset": preset.pk}, format="json")
        self.assertEqual(updated.status_code, 200)
        self.assertEqual((updated.data["text"], updated.data["callback_text"], updated.data["url"]), ("下级", "", ""))
        new = self.bot.button_presets.create(text="另一个预设", callback_text="新说明")
        selected = self.client.patch(path, {"preset": new.pk, "url": self.link}, format="json").json()
        self.assertEqual((selected["text"], selected["callback_text"], selected["url"]), (new.text, "新说明", self.link))
        self.assertEqual(self.client.get(path).json()["preset"], new.pk)
        plain = self.client.patch(path, {"module": "menu", "url": ""}, format="json")
        self.assertEqual(plain.status_code, 200)
        self.assertIsNone(plain.data["preset"])
        self.assertEqual(self.bot.buttons.get(pk=first.data["id"]).text, "指引")
        self.assertEqual(self.bot.button_presets.get(pk=preset.pk).callback_text, "说明")
        self.assertEqual(self.bot.button_presets.get(pk=new.pk).url, "")

    def test_reject_invalid_references_and_snapshot_fields_without_writes(self):
        preset = self.bot.button_presets.create(text="说明")
        foreign = self.other.button_presets.create(text="说明")
        for fields, key in (
            ({}, "preset"), ({"preset": foreign.pk}, "preset"), ({"preset": None}, "preset"),
            ({"preset": 2**63}, "preset"), ({"preset": preset.pk, "module": "menu"}, "preset"),
            ({"preset": preset.pk, "text": "多\n行"}, "text"), ({"preset": preset.pk, "url": "ftp://example.org"}, "url"),
            ({"preset": preset.pk, "callback_text": "{content}{content}"}, "callback_text"),
            ({"preset": preset.pk, "submenu": {"extra": {}}}, "submenu"),
            ({"module": "menu"}, "text"), ({"module": "menu", "text": "菜单", "url": self.link}, "url"),
        ):
            with self.subTest(fields=fields):
                response = self.place(**fields)
                self.assertEqual(response.status_code, 400)
                self.assertIn(key, response.json())
        self.assertFalse(self.bot.buttons.exists())
        button = self.bot.buttons.create(module="preset", preset=preset, text="新标签")
        path = f"/api/bot-buttons/{button.pk}/"
        moved = self.client.patch(path, {"bot": self.other.pk}, format="json")
        self.assertEqual(moved.status_code, 400)
        self.assertIn("preset", moved.json())
        button.refresh_from_db()
        self.assertEqual((button.bot, button.preset), (self.bot, preset))
        button.preset = foreign
        with self.assertRaises(ValidationError) as caught:
            button.full_clean()
        self.assertIn("preset", caught.exception.message_dict)

    def test_saved_reference_is_rechecked_under_lock(self):
        preset = self.bot.button_presets.create(text="临时入口")
        serializer = TelegramBotButtonSerializer(data={"bot": self.bot.pk, "module": "preset", "preset": preset.pk})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        preset.delete()
        with self.assertRaises(ApiValidationError) as caught:
            serializer.save()
        self.assertIn("preset", caught.exception.detail)
        self.assertFalse(self.bot.buttons.exists())

    def test_clone_remaps_used_and_unplaced_presets_and_preserves_custom_snapshots(self):
        saved = self.bot.button_presets.create(text="帮助", callback_text="原文", url=self.link)
        self.bot.button_presets.create(text="暂未放置")
        parent = self.bot.buttons.create(module="preset", text="更多", preset=saved, url=self.link)
        child = self.bot.buttons.create(module="preset", text="下级", preset=saved, parent=parent, callback_text="自定义")
        child.full_clean()
        with self.assertRaises(RestrictedError):
            saved.delete()
        response = self.client.post(f"/api/bots/{self.bot.pk}/clone/", {}, format="json")
        self.assertEqual(response.status_code, 201)
        clone = self.bot.clones.get()
        self.assertEqual(clone.button_presets.count(), 2)
        copied = clone.button_presets.get(text=saved.text)
        self.assertNotEqual(copied.pk, saved.pk)
        self.assertEqual((copied.callback_text, copied.url), ("原文", self.link))
        root = clone.buttons.get(parent=None)
        leaf = clone.buttons.get(parent=root)
        self.assertEqual((root.preset_id, leaf.preset_id), (copied.pk, copied.pk))
        self.assertEqual((root.text, root.url, leaf.callback_text, leaf.url), ("更多", self.link, "自定义", ""))
        self.assertEqual(self.client.delete(f"/api/bots/{self.bot.pk}/").status_code, 204)
        self.assertEqual(clone.buttons.count(), 2)
        self.assertEqual(clone.button_presets.count(), 2)
        self.assertFalse(TelegramBotButtonPreset.objects.filter(pk=saved.pk).exists())

    def test_legacy_cross_bot_reference_aborts_whole_clone(self):
        self.bot.button_presets.create(text="合法预设")
        foreign = self.other.button_presets.create(text="外部预设")
        self.bot.buttons.create(module="preset", preset=foreign, text="错误引用")
        response = self.client.post(f"/api/bots/{self.bot.pk}/clone/", {}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("preset", response.json())
        self.assertFalse(self.bot.clones.exists())
        self.assertEqual(TelegramBotButtonPreset.objects.count(), 2)


class ButtonPresetConcurrencyTests(TransactionTestCase):
    def test_simultaneous_submissions_store_one_preset(self):
        bot = TelegramBot.objects.create(name="并发保存")
        ready = Barrier(2, timeout=15)

        def submit():
            try:
                ready.wait()
                for attempt in range(10):
                    try:
                        item, created = save_button_preset(bot=bot, text="指引", callback_text="说明", url="")
                        return item.pk, created
                    except OperationalError as exc:
                        # 内存 SQLite 在写入冲突时立即返回锁错误，按原内容重试。
                        if connection.vendor != "sqlite" or "locked" not in str(exc) or attempt == 9:
                            raise
                        time.sleep(0.02)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            results = [pool.submit(submit) for _ in range(2)]
        preset = bot.button_presets.get()
        self.assertCountEqual([result.result() for result in results], [(preset.pk, True), (preset.pk, False)])
