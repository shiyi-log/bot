"""按钮编辑与删除使用表单打开时的归属和版本。"""

from unittest.mock import patch
from urllib.parse import urlencode

from django.test import TestCase
from rest_framework.test import APIClient

from botcore.api.bot.views import TelegramBotButtonViewSet
from botcore.models import TelegramBot, TelegramBotButton


class ButtonWriteConditionTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.source = TelegramBot.objects.create(name="原机器人")
        self.target = TelegramBot.objects.create(name="新机器人")
        self.button = self.source.buttons.create(text="原文案", module="welcome")
        self.path = f"/api/bot-buttons/{self.button.pk}/"
        row = self.client.get("/api/bot-buttons/", {"bot": self.source.pk}).data["results"][0]
        self.version = row["updated_at"]
        self.original = self.scoped_path(row)

    def scoped_path(self, row):
        return self.path + "?" + urlencode({"bot": row["bot"], "expected_updated_at": row["updated_at"]})

    def test_explicit_move_rejects_old_text_full_edit_and_delete(self):
        moved = self.client.patch(self.original, {"bot": self.target.pk, "text": "新文案"}, format="json")
        self.assertEqual(moved.status_code, 200)
        self.assertEqual(moved.data["bot"], self.target.pk)
        old_form = {"bot": self.source.pk, "text": "原文案", "module": "welcome", "row": 2}
        self.assertEqual(self.client.patch(self.original, {"text": "旧页"}, format="json").status_code, 404)
        self.assertEqual(self.client.put(self.original, old_form, format="json").status_code, 404)
        self.assertEqual(self.client.delete(self.original).status_code, 404)
        self.button.refresh_from_db()
        self.assertEqual((self.button.bot_id, self.button.text, self.button.row), (self.target.pk, "新文案", 1))
        self.assertEqual(self.client.delete(self.scoped_path(moved.data)).status_code, 204)
        self.assertEqual(self.client.delete(self.scoped_path(moved.data)).status_code, 404)

    def test_earlier_version_rejects_writes_even_with_same_owner_and_clock_tick(self):
        with patch("botcore.api.bot.serializers.timezone.now", return_value=self.button.updated_at):
            edited = self.client.patch(self.original, {"text": "已改"}, format="json")
        self.assertEqual(edited.status_code, 200)
        self.assertNotEqual(edited.data["updated_at"], self.version)
        self.assertEqual(self.client.patch(self.original, {"row": 2}, format="json").status_code, 409)
        self.assertEqual(self.client.put(self.original, {}, format="json").status_code, 409)
        self.assertEqual(self.client.delete(self.original).status_code, 409)
        version_only = self.path + "?" + urlencode({"expected_updated_at": self.version})
        self.assertEqual(self.client.delete(version_only).status_code, 409)
        self.button.refresh_from_db()
        self.assertEqual((self.button.text, self.button.row), ("已改", 1))
        self.assertEqual(self.client.delete(self.scoped_path(edited.data)).status_code, 204)

    def test_malformed_or_ambiguous_conditions_do_not_disable_checks(self):
        for query in (
            "bot=", "bot=bad", "bot=0", "bot=1&bot=2",
            "expected_updated_at=", "expected_updated_at=bad", "expected_updated_at=2026-01-01",
            "expected_updated_at=invalid&" + urlencode({"expected_updated_at": self.version}),
        ):
            with self.subTest(query=query):
                path = f"{self.path}?{query}"
                self.assertEqual(self.client.patch(path, {"row": 2}, format="json").status_code, 400)
                self.assertEqual(self.client.delete(path).status_code, 400)
        self.button.refresh_from_db()
        self.assertEqual(self.button.row, 1)

    def test_deleted_original_bot_is_a_missing_target(self):
        self.source.delete()
        self.assertEqual(self.client.delete(self.original).status_code, 404)

    def test_delete_rechecks_version_after_request_lookup(self):
        destroy = TelegramBotButtonViewSet.perform_destroy

        def edit_before_destroy(view, button):
            concurrent = TelegramBotButton.objects.get(pk=button.pk)
            concurrent.text = "另一页刚保存"
            concurrent.save(update_fields=["text", "updated_at"])
            destroy(view, button)

        with patch.object(TelegramBotButtonViewSet, "perform_destroy", edit_before_destroy):
            self.assertEqual(self.client.delete(self.original).status_code, 409)
        self.button.refresh_from_db()
        self.assertEqual(self.button.text, "另一页刚保存")

    def test_update_rechecks_owner_even_if_move_preserved_timestamp(self):
        update = TelegramBotButtonViewSet.perform_update

        def move_before_update(view, serializer):
            TelegramBotButton.objects.filter(pk=self.button.pk).update(bot=self.target)
            update(view, serializer)

        with patch.object(TelegramBotButtonViewSet, "perform_update", move_before_update):
            self.assertEqual(self.client.patch(self.original, {"row": 2}, format="json").status_code, 404)
        self.button.refresh_from_db()
        self.assertEqual((self.button.bot_id, self.button.row), (self.target.pk, 1))

    def test_legacy_client_can_omit_both_conditions(self):
        self.assertEqual(self.client.patch(self.path, {"row": 2}, format="json").status_code, 200)
        self.assertEqual(self.client.delete(self.path).status_code, 204)
