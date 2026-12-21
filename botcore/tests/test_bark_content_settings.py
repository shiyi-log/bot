"""个人 Bark 推送范围由设备主人授权。后台只能直接收窄，不能代为扩大。"""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone as datetime_timezone
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from botcore.crypto import encrypt_text
from botcore.models import (
    BarkBinding, BarkPersonalNotice, ModuleSwitch, TelegramBot, TelegramBotUser, TelegramLoginAccount, TelegramUser,
)
from botcore.private_notices.models import NoticePreference
from botcore.services.bark_bindings import perform_bark_action
from botcore.services.bark_content import content_state


@patch.dict(os.environ, ENABLE_BARK_NETWORK="1", ENABLE_TELEGRAM_ACCOUNT_NETWORK="0")
class BarkContentSettingsTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.bot = TelegramBot.objects.create(name="测试", enabled=True, telegram_id=701)
        self.user = TelegramUser.objects.create(telegram_id=2**60 + 77)
        TelegramBotUser.objects.create(bot=self.bot, user=self.user, private_seen=True)
        self.url = f"/api/users/{self.user.pk}/notification-settings/?bot={self.bot.pk}"
        self.binding = BarkBinding.objects.create(
            bot=self.bot, user=self.user, telegram_bot_id=self.bot.telegram_id, device_key="synthetic-device-key",
        )

    def read(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()

    def save(self, form, mode, status=200, **updates):
        payload = {"revision": form["revision"], "bark_content": mode, **updates}
        response = self.client.patch(self.url, payload, format="json")
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def select(self, action, version):
        return perform_bark_action(
            bot=self.bot, telegram_bot_id=self.bot.telegram_id, telegram_user_id=self.user.telegram_id,
            action=action, expected_version=version,
        )

    def test_legacy_device_defaults_to_private_and_pending_does_not_enable_anything(self):
        first = self.read()
        self.assertEqual(first["bark_content"], {"mode": "private", "pending": None})
        self.assertEqual(self.read(), first)
        self.assertFalse(NoticePreference.objects.exists())
        old = content_state(self.binding)
        waiting = self.save(first, "full", switches={"resource": False})
        self.assertEqual(waiting["bark_content"], {"mode": "private", "pending": "full"})
        self.assertFalse(waiting["switches"]["resource"])
        self.assertEqual(self.read(), waiting)
        self.assertEqual(self.save(waiting, "full"), waiting)
        self.assertIn("失效", self.select("ok_full", old.revision).message)
        self.save(first, "private", 409)
        self.binding.refresh_from_db()
        self.assertIsNone(self.binding.private_account_id)
        self.assertFalse(BarkPersonalNotice.objects.exists())
        for hidden in (str(self.user.telegram_id), "synthetic-device-key", self.binding.device_key,
                       str(self.binding.version), self.binding.version.hex, content_state(self.binding).revision):
            self.assertNotIn(hidden, str(waiting))

    def test_admin_cannot_restore_body_after_owner_opt_out_and_old_form_cannot_overwrite(self):
        original = self.read()
        waiting = self.save(original, "full")
        version = content_state(self.binding).revision
        self.assertEqual(self.select("ok_full", version).content_mode, "full")
        self.save(waiting, "private", 409)
        full = self.read()
        self.assertEqual(full["bark_content"], {"mode": "full", "pending": None})
        self.assertIn("失效", self.select("ok_full", version).message)
        before = content_state(self.binding)
        summary = self.save(full, "summary")
        self.assertEqual(summary["bark_content"], {"mode": "summary", "pending": None})
        self.assertIn("失效", self.select("ok_full", before.revision).message)
        self.assertEqual(self.save(summary, "full")["bark_content"], {"mode": "summary", "pending": "full"})
        active = content_state(self.binding)
        self.select("c_private", active.revision)
        self.assertEqual(self.read()["bark_content"], {"mode": "private", "pending": None})
        self.assertIn("失效", self.select("ok_full", active.revision).message)

    def test_pending_revision_and_ciphertext_invalidation_are_independent(self):
        self.select("ok_summary", content_state(self.binding).revision)
        before = content_state(self.binding)
        notice = BarkPersonalNotice.objects.create(
            binding=self.binding, message_id=70, version=self.binding.version,
            private_preview=encrypt_text("模拟预览"), lease_id=uuid4(),
        )
        test_push = BarkPersonalNotice.objects.create(binding=self.binding, version=self.binding.version)
        waiting = self.save(self.read(), "full")
        current = content_state(self.binding)
        self.assertEqual((current.mode, current.pending), ("summary", "full"))
        self.assertNotEqual(current.revision, before.revision)
        self.assertEqual(current.delivery_revision, before.delivery_revision)
        cancelled = self.save(waiting, "summary")
        self.assertEqual(cancelled["bark_content"], {"mode": "summary", "pending": None})
        self.assertIn("失效", self.select("ok_full", current.revision).message)
        notice.refresh_from_db()
        self.assertIsNotNone(notice.private_preview)
        self.save(cancelled, "private")
        notice.refresh_from_db()
        test_push.refresh_from_db()
        self.assertIsNone(notice.private_preview)
        self.assertIsNone(notice.lease_id)
        self.assertIsNone(notice.next_attempt_at)
        self.assertIsNotNone(test_push.next_attempt_at)
        self.assertNotEqual(content_state(self.binding).delivery_revision, before.delivery_revision)

    def test_owner_reselecting_current_scope_expires_old_confirmation_only(self):
        for mode, operation in (("private", "c_private"), ("summary", "ok_summary")):
            if mode == "summary":
                self.select(operation, content_state(self.binding).revision)
            previous = content_state(self.binding)
            self.assertEqual(self.select(operation, previous.revision).content_mode, mode)
            current = content_state(self.binding)
            self.assertNotEqual(current.revision, previous.revision)
            self.assertEqual(current.delivery_revision, previous.delivery_revision)
            self.assertEqual(current.since, previous.since)
            self.assertIn("失效", self.select("ok_full", previous.revision).message)
            latest = self.read()
            self.assertEqual(self.save(latest, mode), latest)

    @patch.dict(os.environ, ENABLE_TELEGRAM_ACCOUNT_NETWORK="1")
    def test_only_current_private_on_can_carry_preselection_and_pending_is_not_granted(self):
        TelegramLoginAccount.objects.create(
            phone="synthetic", status="logged_in", telegram_id=self.user.telegram_id, session_string="synthetic",
        )
        old = content_state(self.binding)
        selected = self.select("ok_summary", old.revision)
        self.save(self.read(), "full")
        for version in (self.binding.version.hex, old.revision, selected.content_revision):
            self.assertIn("失效", self.select("private_on", version).message)
            self.binding.refresh_from_db()
            self.assertIsNone(self.binding.private_account_id)
        before = content_state(self.binding)
        enabled = self.select("private_on", before.revision)
        self.assertTrue(enabled.private_enabled)
        self.binding.refresh_from_db()
        active = content_state(self.binding)
        self.assertEqual((active.mode, active.pending), ("summary", "full"))
        self.assertEqual(active.since, self.binding.private_since)
        self.assertNotEqual(active.revision, before.revision)
        self.assertEqual(enabled.content_revision, active.revision)
        # 同一时刻使用不同 UTC 偏移表示，不能使内容选择失效。
        self.binding.private_since = active.since.astimezone(datetime_timezone(timedelta(hours=8)))
        self.assertEqual(content_state(self.binding), active)

    @patch.dict(os.environ, ENABLE_TELEGRAM_ACCOUNT_NETWORK="1")
    def test_legacy_listener_restart_rejects_old_authorization_and_pending_request(self):
        account = TelegramLoginAccount.objects.create(
            phone="synthetic", status="logged_in", telegram_id=self.user.telegram_id, session_string="synthetic",
        )
        self.select("private_on", content_state(self.binding).revision)
        self.binding.refresh_from_db()
        self.select("ok_summary", content_state(self.binding).revision)
        waiting = self.save(self.read(), "full")
        previous = content_state(self.binding)
        # 模拟旧版只写两个监听字段，既不轮换设备版本，也不认识新偏好。
        device = BarkBinding.objects.filter(pk=self.binding.pk)
        device.update(private_account=None, private_since=None)
        self.binding.refresh_from_db()
        self.assertEqual(self.read()["bark_content"], {"mode": "private", "pending": None})
        device.update(private_account=account, private_since=timezone.now() + timedelta(seconds=1))
        self.binding.refresh_from_db()
        self.assertEqual(self.read()["bark_content"], {"mode": "private", "pending": None})
        self.assertIn("失效", self.select("ok_full", previous.revision).message)
        self.save(waiting, "full", 409)
        device.update(private_account=None, private_since=None)
        self.binding.refresh_from_db()
        resumed = self.select("private_on", content_state(self.binding).revision)
        self.assertTrue(resumed.private_enabled)
        self.assertEqual((resumed.content_mode, resumed.content_pending), ("private", ""))

    def test_switch_updates_keep_authorization_and_stale_device_or_malformed_data_fail_closed(self):
        self.select("ok_summary", content_state(self.binding).revision)
        confirmed = content_state(self.binding)
        response = self.client.patch(self.url, {
            "revision": self.read()["revision"], "switches": {"resource": False},
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(content_state(self.binding), confirmed)
        preference = NoticePreference.objects.get()
        original = dict(preference.rules["bark_content"])
        for value in (None, [], {"mode": "full"}, {**original, "mode": "invalid"},
                      {**original, "since": None}, {**original, "since": "2020-01-01"},
                      {**original, "binding": uuid4().hex}):
            with self.subTest(entry=value):
                preference.rules["bark_content"] = value
                self.assertEqual(content_state(self.binding, preference).mode, "private")
        BarkBinding.objects.filter(pk=self.binding.pk).update(version=uuid4())
        self.save(response.json(), "summary", 409)
        self.assertEqual(self.read()["bark_content"], {"mode": "private", "pending": None})

    def test_disabled_bot_yields_listener_and_revokes_its_old_content(self):
        account = TelegramLoginAccount.objects.create(
            phone="synthetic", status="logged_in", telegram_id=self.user.telegram_id, session_string="synthetic",
        )
        with patch.dict(os.environ, ENABLE_TELEGRAM_ACCOUNT_NETWORK="1"):
            self.assertTrue(self.select("private_on", content_state(self.binding).revision).private_enabled)
        self.binding.refresh_from_db()
        self.assertEqual(self.select("ok_full", content_state(self.binding).revision).content_mode, "full")
        queued = BarkPersonalNotice.objects.create(
            binding=self.binding, message_id=72, version=self.binding.version,
            private_preview=encrypt_text("不应转发的预览"),
        )
        TelegramBot.objects.filter(pk=self.bot.pk).update(enabled=False)
        other = TelegramBot.objects.create(name="另一台", enabled=True, telegram_id=700)
        TelegramBotUser.objects.create(bot=other, user=self.user, private_seen=True)
        current = BarkBinding.objects.create(
            bot=other, user=self.user, telegram_bot_id=other.telegram_id, device_key="other-synthetic-device",
        )
        with patch.dict(os.environ, ENABLE_TELEGRAM_ACCOUNT_NETWORK="1"):
            perform_bark_action(
                bot=other, telegram_bot_id=other.telegram_id, telegram_user_id=self.user.telegram_id,
                action="private_on", expected_version=content_state(current).revision,
            )
        current.refresh_from_db()
        self.binding.refresh_from_db()
        queued.refresh_from_db()
        self.assertEqual(current.private_account_id, account.pk)
        self.assertIsNone(self.binding.private_account_id)
        self.assertIsNone(queued.private_preview)
        self.assertEqual(content_state(self.binding).mode, "private")
        self.assertEqual(content_state(current).mode, "private")

    def test_invalid_controls_and_disabled_or_missing_bindings_are_not_writable(self):
        first = self.read()
        for mode in (None, "", True, 1, "FULL", "text", {"mode": "full"}, ["summary"]):
            with self.subTest(mode=mode):
                self.save(first, mode, 400, switches={"private": False})
        self.save(first, "full", 400, confirmed=True)
        self.assertEqual(first, self.read())
        for module in ("bark", "accounts"):
            switch = ModuleSwitch.objects.create(key=module, enabled=False)
            unavailable = self.read()
            self.assertIsNone(unavailable["bark_content"])
            self.save(unavailable, "full", 403)
            switch.delete()
        self.binding.delete()
        self.save(first, "full", 409)
        absent = self.read()
        self.assertIsNone(absent["bark_content"])
        self.save(absent, "full", 400)
        self.assertFalse(NoticePreference.objects.exists())

    @override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
    def test_permissions_cannot_be_bypassed_via_content_only_change(self):
        regular = get_user_model().objects.create_user("regular")
        self.client.force_login(regular)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.save({"revision": "a" * 64}, "full", 403)
        self.assertFalse(NoticePreference.objects.exists())


@override_settings(DEBUG=True, BOT_BACKOFFICE_REQUIRE_AUTH=False, ALLOWED_HOSTS=["127.0.0.1"])
class BarkSettingsConcurrencyTests(TransactionTestCase):
    def test_only_one_concurrent_admin_request_can_use_the_same_revision(self):
        bot = TelegramBot.objects.create(name="并发设置", telegram_id=72, enabled=True)
        user = TelegramUser.objects.create(telegram_id=71)
        TelegramBotUser.objects.create(bot=bot, user=user, private_seen=True)
        device = BarkBinding.objects.create(
            bot=bot, telegram_bot_id=bot.telegram_id, user=user, device_key="synthetic-device",
        )
        url = f"/api/users/{user.pk}/notification-settings/?bot={bot.pk}"
        revision = APIClient(HTTP_HOST="127.0.0.1").get(url).json()["revision"]
        ready = Barrier(2, timeout=10)

        def submit(mode):
            try:
                client = APIClient(HTTP_HOST="127.0.0.1")
                ready.wait()
                response = client.patch(url, {"revision": revision, "bark_content": mode}, format="json")
                return response.status_code, mode
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = dict(pool.map(submit, ("summary", "full")))
        self.assertEqual(set(results), {200, 409})
        self.assertEqual(NoticePreference.objects.count(), 1)
        state = content_state(device)
        self.assertEqual((state.mode, state.pending), ("private", results[200]))
