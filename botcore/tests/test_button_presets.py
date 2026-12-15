"""多级菜单预设、配置覆盖及旧版本兼容。"""

from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient

from botcore.api.operator_access import OPERATOR_GROUP
from botcore.bot.button_presets import render_submenu, submenu_action_enabled
from botcore.models import TelegramBot, TelegramBotButton


PRESETS_URL = "/api/bot-buttons/submenu-presets/"
CUSTOM = {"text": "资源变化", "row": 4, "position": 2, "enabled": True}


class ButtonPresetTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.bot = TelegramBot.objects.create(name="原机器人", enabled=True)

    def create_button(self, module="tron_monitor", **params):
        return self.client.post("/api/bot-buttons/", {
            "bot": self.bot.pk, "module": module, "text": "入口", **params,
        }, format="json")

    def test_presets_and_saved_changes_are_independent(self):
        response = self.client.get(PRESETS_URL)
        self.assertEqual(response.status_code, 200)
        presets = response.json()
        self.assertEqual(set(presets), {"profile", "tron_monitor", "tron_price_888", "shop", "clone"})
        self.assertEqual(presets["tron_monitor"]["resource"], {
            "text": "资源监听", "row": 1, "position": 2, "enabled": True,
        })
        config = {"resource": {**CUSTOM, "text": "  资源变化  "}, "transfer": presets["tron_monitor"]["transfer"]}
        created = self.create_button(submenu=config)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.data["submenu"], {"resource": CUSTOM})
        self.assertEqual(created.data["submenu_presets"], presets["tron_monitor"])
        path = f"/api/bot-buttons/{created.data['id']}/"
        version = urlencode({"bot": self.bot.pk, "expected_updated_at": created.data["updated_at"]})
        renamed = self.client.patch(f"{path}?{version}", {"text": "新入口"}, format="json")
        self.assertEqual(renamed.data["submenu"], {"resource": CUSTOM})
        stale = self.client.patch(f"{path}?{version}", {"submenu": {}}, format="json")
        self.assertEqual(stale.status_code, 409)
        listed = self.client.get("/api/bot-buttons/", {"bot": self.bot.pk})
        self.assertEqual(listed.data["results"][0]["submenu"], {"resource": CUSTOM})
        clone = self.client.post(f"/api/bots/{self.bot.pk}/clone/", {}, format="json")
        self.assertEqual(clone.status_code, 201)
        cloned_button = TelegramBotButton.objects.get(bot_id=clone.data["id"])
        self.assertEqual(cloned_button.submenu, {"resource": CUSTOM})
        self.assertEqual(self.client.patch(path, {"submenu": {}}, format="json").data["submenu"], {})
        cloned_button.refresh_from_db()
        self.assertEqual(cloned_button.submenu, {"resource": CUSTOM})
        self.assertEqual(self.client.get(PRESETS_URL).json(), presets)

    def test_bark_preserves_legacy_monitor_overrides_in_its_new_default_slot(self):
        layout = {"resource": {**CUSTOM, "position": 1}}
        response = self.create_button(submenu=layout)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["submenu"], layout)
        self.assertEqual(response.data["submenu_presets"]["bark"]["row"], 5)
        button = TelegramBotButton.objects.get(pk=response.data["id"])
        self.assertEqual(render_submenu(button, {"resource": "a", "bark": "b"}), [
            [{"text": "资源变化", "callback_data": "a"}],
            [{"text": "Bark 通知", "callback_data": "b"}],
        ])
        presets = self.client.get(PRESETS_URL).json()["tron_monitor"]
        self.assertEqual(presets["bark"]["row"], 4)
        conflict = self.client.patch(f"/api/bot-buttons/{button.pk}/", {
            "submenu": {**layout, "bark": presets["bark"]},
        }, format="json")
        self.assertEqual(conflict.status_code, 400)

    def test_price_presets_and_nested_overrides_are_independent_and_cloned(self):
        presets = self.client.get(PRESETS_URL).json()
        price = {
            "floor": {"text": "📊 地板价", "row": 1, "position": 1, "enabled": True},
            "rate": {"text": "💱 汇率", "row": 1, "position": 2, "enabled": True},
            "mine": {"text": "📋 我的监控", "row": 2, "position": 1, "enabled": True},
        }
        self.assertEqual(presets["tron_price_888"], price)
        monitor = presets["tron_monitor"]
        for action, item in price.items():
            self.assertEqual(monitor[f"price_888.{action}"], item)
        layout = {
            "price_888": {**monitor["price_888"], "text": "号码菜单"},
            "price_888.floor": {**price["floor"], "text": "低价", "row": 4},
            "price_888.rate": {**price["rate"], "enabled": False},
            "price_888.mine": price["mine"],
        }
        result = self.create_button(submenu=layout)
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(result.data["submenu_presets"]["bark"]["row"], 4)
        saved = {key: item for key, item in layout.items() if key != "price_888.mine"}
        self.assertEqual(result.data["submenu"], saved)
        menu = self.bot.buttons.get()
        menu.full_clean()
        callbacks = {f"price_888.{key}": key for key in price}
        self.assertEqual(render_submenu(menu, callbacks), [
            [{"text": "📋 我的监控", "callback_data": "mine"}],
            [{"text": "低价", "callback_data": "floor"}],
        ])
        self.assertFalse(submenu_action_enabled(menu, "price_888.rate"))
        self.assertTrue(submenu_action_enabled(menu, "price_888.floor"))
        shortcut = self.create_button(module="tron_price_888", row=2, submenu={
            "mine": {**price["mine"], "text": "独立设置"},
        })
        self.assertEqual(shortcut.status_code, 201, shortcut.data)
        self.assertEqual(shortcut.data["submenu_presets"], price)
        self.assertEqual(shortcut.data["submenu"]["mine"]["text"], "独立设置")
        clone = self.client.post(f"/api/bots/{self.bot.pk}/clone/", {}, format="json")
        self.assertEqual(clone.status_code, 201)
        buttons = TelegramBotButton.objects.filter(bot_id=clone.data["id"])
        self.assertEqual(buttons.get(module="tron_monitor").submenu, saved)
        self.assertEqual(buttons.get(module="tron_price_888").submenu, shortcut.data["submenu"])
        path = f"/api/bot-buttons/{menu.pk}/"
        layout["price_888"]["enabled"] = False
        disabled = self.client.patch(path, {"submenu": layout}, format="json")
        self.assertEqual(disabled.status_code, 200, disabled.data)
        menu.refresh_from_db()
        self.assertFalse(submenu_action_enabled(menu, "price_888.floor"))
        self.assertEqual(render_submenu(menu, callbacks), [])
        self.assertEqual(menu.submenu["price_888.floor"]["text"], "低价")
        reset = self.client.patch(path, {"submenu": {}}, format="json")
        self.assertEqual(reset.data["submenu"], {})
        self.assertEqual(reset.data["submenu_presets"], monitor)

    def test_nested_presets_validate_each_sibling_group_and_allowed_paths(self):
        presets = self.client.get(PRESETS_URL).json()
        monitor = presets["tron_monitor"]
        for children in (True, False):
            disabled = {
                key: {**item, "enabled": False}
                for key, item in monitor.items() if ("." in key) == children
            }
            result = self.create_button(submenu=disabled)
            self.assertEqual(result.status_code, 400, result.data)
        for action, changed in (
            ("price_888.rate", {"position": 1, "enabled": False}),
            ("price_888.rate", {"text": "两行\n文字"}),
            ("price_888.rate", {"callback_data": "任意动作"}),
            ("price_888.unknown", {}), ("price_888.mine.edit", {}), ("bark.floor", {}), ("rate", {}),
        ):
            with self.subTest(action=action, changed=changed):
                config = {action: {**monitor["price_888.rate"], **changed}}
                self.assertEqual(self.create_button(submenu=config).status_code, 400)
        wrong_path = self.create_button(module="tron_price_888", submenu={"price_888.floor": CUSTOM})
        self.assertEqual(wrong_path.status_code, 400)
        self.assertFalse(TelegramBotButton.objects.exists())

    def test_module_changes_drop_old_actions_and_legacy_requests_use_defaults(self):
        created = self.create_button(module="profile")
        self.assertEqual(created.data["submenu"], {})
        path = f"/api/bot-buttons/{created.data['id']}/"
        saved = self.client.patch(path, {"submenu": {"home": CUSTOM}}, format="json")
        self.assertEqual(saved.data["submenu"], {"home": CUSTOM})
        changed = self.client.patch(path, {"module": "shop"}, format="json")
        self.assertEqual(changed.data["submenu"], {})
        self.assertEqual(changed.data["submenu_presets"]["home"]["text"], "我的钱包")
        link = self.client.patch(path, {"module": "", "url": "https://example.com/"}, format="json")
        self.assertEqual(link.data["submenu_presets"], {})
        self.assertEqual(self.client.patch(path, {"submenu": {"home": CUSTOM}}, format="json").status_code, 400)

    def test_swapped_slots_and_disabled_items_apply_together_without_changing_server_actions(self):
        presets = self.client.get(PRESETS_URL).json()["profile"]
        overrides = {
            "home": {**presets["home"], "position": 2, "enabled": False},
            "deposit": {**presets["deposit"], "position": 1, "text": "💰" * 64},
            "orders": {**presets["orders"], "row": 20, "position": 8},
        }
        created = self.create_button(
            module="profile", placement="keyboard", submenu=overrides, submenu_presets={"other": CUSTOM},
        )
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.data["submenu_presets"], presets)
        button = TelegramBotButton.objects.get(pk=created.data["id"])
        self.assertEqual(button.submenu, overrides)
        path = f"/api/bot-buttons/{button.pk}/"
        disabled = {key: {**item, "enabled": False} for key, item in presets.items()}
        rejected = self.client.patch(path, {"submenu": disabled}, format="json")
        self.assertEqual(rejected.status_code, 400)
        button.refresh_from_db()
        self.assertEqual(button.submenu, overrides)
        self.assertEqual(render_submenu(button, {"deposit": "deposit:1", "home": "home"}), [
            [{"text": "💰" * 64, "callback_data": "deposit:1"}],
        ])

    def test_reject_invalid_or_overlapping_actions_even_when_disabled(self):
        bad_items = [
            {}, None, {**CUSTOM, "text": " "}, {**CUSTOM, "text": "a\nb"}, {**CUSTOM, "text": "字" * 65},
            {**CUSTOM, "text": "A\u0000B"}, {**CUSTOM, "text": 1}, {**CUSTOM, "row": 1.0},
            {**CUSTOM, "row": True}, {**CUSTOM, "row": 21}, {**CUSTOM, "position": 0},
            {**CUSTOM, "position": 9}, {**CUSTOM, "enabled": 1}, {**CUSTOM, "callback_data": "x"},
            {**CUSTOM, "row": 1, "position": 1, "enabled": False},
        ]
        for config in [[], {"unknown": CUSTOM}, *({"resource": item} for item in bad_items)]:
            with self.subTest(config=config):
                response = self.create_button(submenu=config)
                self.assertEqual(response.status_code, 400)
                self.assertIn("submenu", response.data)
                button = TelegramBotButton(bot=self.bot, module="tron_monitor", text="入口", submenu=config)
                with self.assertRaises(ValidationError) as error:
                    button.full_clean()
                self.assertIn("submenu", error.exception.message_dict)
        denied = self.create_button(module="clone", submenu={"confirm": {**CUSTOM, "enabled": False}})
        self.assertEqual(denied.status_code, 400)
        self.assertFalse(TelegramBotButton.objects.exists())

    def test_rendering_uses_only_current_enabled_actions_and_supplied_callbacks(self):
        button = TelegramBotButton(module="profile", submenu={
            "home": {**CUSTOM, "position": 1, "enabled": False},
            "orders": {**CUSTOM, "position": 3, "text": "已购订单"},
            "deposit": {**CUSTOM, "text": "充值入口"},
        })
        rows = render_submenu(button, {
            "orders": "orders:1", "deposit": "deposit:1", "home": "home", "ledger": "ledger:1", "unknown": "x",
        })
        self.assertEqual(rows, [
            [{"text": "余额明细", "callback_data": "ledger:1"}],
            [{"text": "充值入口", "callback_data": "deposit:1"}, {"text": "已购订单", "callback_data": "orders:1"}],
        ])
        self.assertFalse(submenu_action_enabled(button, "home"))
        self.assertFalse(submenu_action_enabled(button, "unknown"))
        self.assertTrue(submenu_action_enabled(button, "ledger"))
        self.assertTrue(submenu_action_enabled(button, "orders"))

    @override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True, ALLOWED_HOSTS=["127.0.0.1"])
    def test_only_button_readers_can_load_presets(self):
        self.client = APIClient(HTTP_HOST="127.0.0.1")
        self.assertEqual(self.client.get(PRESETS_URL).status_code, 401)
        user = get_user_model().objects.create_user("管理员")
        self.client.force_login(user)
        self.assertEqual(self.client.get(PRESETS_URL).status_code, 403)
        user.groups.add(Group.objects.get(name=OPERATOR_GROUP))
        self.assertEqual(self.client.get(PRESETS_URL).status_code, 200)


class ButtonPresetMigrationTests(TransactionTestCase):
    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_migration_preserves_current_rows_legacy_inserts_and_customizations(self):
        previous = [("botcore", "0030_telegram_bot_directory")]
        current = [("botcore", "0031_telegrambotbutton_submenu")]
        self.addCleanup(self.restore_schema)
        old = MigrationExecutor(connection).migrate(previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="前一版本")
        legacy = old.get_model("botcore", "TelegramBotButton").objects
        button = legacy.create(bot=bot, text="原菜单", module="profile", callback_text="账户", enabled=False)
        new = MigrationExecutor(connection).migrate(current).apps
        buttons = new.get_model("botcore", "TelegramBotButton").objects
        legacy.create(bot=bot, text="旧客户端", module="clone", position=2)
        self.assertEqual(list(buttons.values_list("submenu", flat=True)), [{}, {}])
        buttons.filter(pk=button.pk).update(submenu={"home": CUSTOM})
        with self.assertRaisesRegex(IrreversibleError, "备份"):
            MigrationExecutor(connection).migrate(previous)
        self.assertEqual(buttons.get(pk=button.pk).submenu, {"home": CUSTOM})
        buttons.filter(pk=button.pk).update(submenu={})
        MigrationExecutor(connection).migrate(previous)
        self.assertEqual(legacy.get(pk=button.pk).callback_text, "账户")
        MigrationExecutor(connection).migrate(current)
        self.assertEqual(list(buttons.values_list("submenu", flat=True)), [{}, {}])
