"""多级按钮的迁移、并发写入、删除保护及后台表单。"""

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.contrib.auth import get_user_model
from django.db import IntegrityError, OperationalError, connection, connections, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from rest_framework.exceptions import ValidationError

from botcore.api.bot.serializers import TelegramBotButtonSerializer
from botcore.models import TelegramBot, TelegramBotButton


class ButtonParentPersistenceTests(TestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="层级测试")
        self.root = self.bot.buttons.create(text="入口", module="menu")

    def test_database_enforces_root_and_child_coordinates(self):
        self.bot.buttons.create(parent=self.root, text="下级", module="welcome")
        for parent in (None, self.root):
            with self.subTest(parent=parent), self.assertRaises(IntegrityError), transaction.atomic():
                self.bot.buttons.create(parent=parent, text="重复", module="welcome", enabled=False)

    def test_parent_and_children_are_rechecked_after_validation(self):
        data = {"bot": self.bot.pk, "parent": self.root.pk, "module": "welcome", "text": "下级"}
        create = TelegramBotButtonSerializer(data=data)
        self.assertTrue(create.is_valid(), create.errors)
        self.root.delete()
        with self.assertRaises(ValidationError) as error:
            create.save()
        self.assertIn("parent", error.exception.detail)
        self.assertFalse(self.bot.buttons.exists())

        parent = self.bot.buttons.create(text="入口", module="menu")
        edit = TelegramBotButtonSerializer(
            parent, data={"module": "", "url": "https://example.com/"}, partial=True,
        )
        self.assertTrue(edit.is_valid(), edit.errors)
        self.bot.buttons.create(parent=parent, text="下级", module="welcome")
        with self.assertRaises(ValidationError) as error:
            edit.save()
        self.assertIn("module", error.exception.detail)
        parent.refresh_from_db()
        self.assertEqual(parent.module, "menu")

    def test_admin_choice_label_ownership_cycle_and_delete_protection(self):
        self.client.force_login(get_user_model().objects.create_superuser("按钮管理员"))
        prefix = "/admin/botcore/telegrambotbutton/"
        link = self.bot.buttons.create(text="链接", url="https://example.com/", position=2)
        other = TelegramBot.objects.create(name="其他机器人").buttons.create(text="另一台", module="menu")
        original = self.bot.buttons.create(text="子按钮", module="welcome", position=3)
        path = f"{prefix}{original.pk}/change/"
        form = self.client.get(path).context["adminform"].form
        self.assertEqual(form.fields["parent"].empty_label, "/start")
        self.assertEqual(list(form.fields["parent"].queryset), [self.root])
        data = {
            "bot": self.bot.pk, "text": original.text, "module": "welcome",
            "row": 1, "position": 1, "placement": "inline", "enabled": "on",
        }
        for parent in (link, other, original):
            invalid = self.client.post(path, {**data, "parent": parent.pk})
            self.assertIn("parent", invalid.context["adminform"].form.errors)
        saved = self.client.post(path, {**data, "parent": self.root.pk})
        self.assertEqual(saved.status_code, 302)
        original.refresh_from_db()
        self.assertEqual(original.parent, self.root)
        cycle = self.client.post(f"{prefix}{self.root.pk}/change/", {**data, "parent": original.pk})
        self.assertIn("parent", cycle.context["adminform"].form.errors)
        self.assertTrue(self.client.post(f"{prefix}{self.root.pk}/delete/", {"post": "yes"}).context["protected"])
        bulk = self.client.post(prefix, {
            "action": "delete_selected", "_selected_action": [self.root.pk, original.pk], "post": "yes",
        })
        self.assertTrue(bulk.context["protected"])
        self.assertTrue(self.bot.buttons.filter(pk=self.root.pk).exists())

    def test_corrupt_source_rolls_back_entire_clone(self):
        self.bot.buttons.create(text="正常按钮", module="profile", parent=self.root)
        orphan = self.bot.buttons.create(text="无效按钮", module="profile", position=2)
        self.bot.buttons.filter(pk=orphan.pk).update(parent_id=orphan.pk)
        response = self.client.post(f"/api/bots/{self.bot.pk}/clone/", {}, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("parent", response.json())
        self.assertFalse(self.bot.clones.exists())


class ButtonParentConcurrentTests(TransactionTestCase):
    def test_opposite_moves_cannot_commit_a_cycle(self):
        bot = TelegramBot.objects.create(name="并发编辑")
        first = bot.buttons.create(text="甲", module="menu")
        second = bot.buttons.create(text="乙", module="menu", position=2)
        ready = Barrier(2, timeout=15)

        def move(button, parent):
            try:
                edit = TelegramBotButtonSerializer(button, data={"parent": parent.pk}, partial=True)
                self.assertTrue(edit.is_valid(), edit.errors)
                ready.wait()
                for attempt in range(10):
                    try:
                        edit.save()
                        return "saved"
                    except ValidationError as exc:
                        self.assertIn("parent", exc.detail)
                        return "rejected"
                    except OperationalError as exc:
                        # 内存 SQLite 写锁竞争会立即失败，按原表单和原版本重试。
                        if connection.vendor != "sqlite" or "locked" not in str(exc) or attempt == 9:
                            raise
                        time.sleep(0.02)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(move, (first, second), (second, first)))
        self.assertCountEqual(results, ["saved", "rejected"])
        self.assertEqual(bot.buttons.filter(parent=None).count(), 1)


class ButtonParentMigrationTests(TransactionTestCase):
    previous = [("botcore", "0036_default_resource_thresholds")]
    target = [("botcore", "0037_button_parent")]

    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_upgrade_preserves_buttons_and_rollback_blocks_incompatible_configuration(self):
        self.addCleanup(self.restore_schema)
        MigrationExecutor(connection).migrate(self.previous)
        # 两条分支同时回退后，执行器返回的中间状态可能仍含另一条分支的字段。
        # 按实际迁移记录复核已退至共同起点，再用该节点的模型读写旧表。
        executor = MigrationExecutor(connection)
        self.assertEqual(executor.migration_plan(self.previous), [])
        old = executor.loader.project_state(self.previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="旧机器人")
        user = old.get_model("botcore", "TelegramUser").objects.create(telegram_id=43)
        old_links = old.get_model("botcore", "TelegramBotUser").objects
        old_links.create(bot=bot, user=user, private_seen=True, keyboard_digest="legacy")
        old_buttons = old.get_model("botcore", "TelegramBotButton").objects
        root = old_buttons.create(bot=bot, text="入口", module="profile", placement="keyboard", callback_text="你好")
        original = old_buttons.values().get()

        current = MigrationExecutor(connection).migrate(self.target).apps
        MigrationExecutor(connection).migrate(self.target)
        buttons = current.get_model("botcore", "TelegramBotButton").objects
        links = current.get_model("botcore", "TelegramBotUser").objects
        self.assertEqual(buttons.values().get(), {**original, "parent_id": None})
        self.assertEqual(links.values_list("keyboard_digest", "keyboard_parent_id").get(), ("legacy", None))

        for fields in ({"parent_id": root.pk, "module": "welcome"}, {"module": "menu", "position": 2}):
            with self.subTest(fields=fields):
                child = buttons.create(bot_id=bot.pk, text="下级", placement="keyboard", enabled=False, **fields)
                with self.assertRaisesRegex(IrreversibleError, "多级按钮"):
                    MigrationExecutor(connection).migrate(self.previous)
                child.refresh_from_db()
                child.delete()

        MigrationExecutor(connection).migrate(self.previous)
        self.assertEqual(old_buttons.values().get(), original)
        self.assertEqual(old_links.get().keyboard_digest, "legacy")
        with self.assertRaises(IntegrityError), transaction.atomic():
            old_buttons.create(bot_id=bot.pk, text="冲突", module="profile", placement="keyboard")
