"""验证客服设置采用 Django 会话、CSRF 和当前令牌身份。"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from botcore.crypto import encrypt_text
from botcore.models import BotSupportSettings, TelegramBot


class PrivateSupportApiTests(TestCase):
    PASSWORD = "synthetic support admin password"
    CHAT_IDS = ["431", "9223372036854775807"]

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        users = get_user_model().objects
        self.admin = users.create_superuser(username="support-admin", password=self.PASSWORD)
        self.staff = users.create_user(username="limited-staff", password=self.PASSWORD, is_staff=True)
        self.bot = TelegramBot.objects.create(
            name="测试客服机器人", telegram_id=999, token_ciphertext=encrypt_text("123:synthetic-token"),
        )
        self.session_url = reverse("private-support-session")
        self.settings_url = reverse("private-support-settings", args=[self.bot.pk])

    def login(self, *, client=None, **headers):
        client = client or self.client
        csrf_token = client.get(self.session_url, **headers).json()["csrf_token"]
        response = client.post(
            self.session_url, {"username": self.admin.username, "password": self.PASSWORD},
            content_type="application/json", HTTP_X_CSRFTOKEN=csrf_token, **headers,
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["authenticated"])
        return response.json()["csrf_token"]

    def store(self, chat_ids, csrf_token, telegram_bot_id="123"):
        return self.client.put(
            self.settings_url, {"admin_chat_ids": chat_ids, "telegram_bot_id": telegram_bot_id},
            content_type="application/json", HTTP_X_CSRFTOKEN=csrf_token,
        )

    def test_settings_are_superuser_only_and_absent_from_public_bot_routes(self):
        BotSupportSettings.objects.create(bot=self.bot, telegram_bot_id=123, admin_chat_ids=self.CHAT_IDS)
        response = self.client.get(self.settings_url, HTTP_AUTHORIZATION="Bearer synthetic")
        self.assertEqual(response.status_code, 401)
        self.assertNotContains(response, self.CHAT_IDS[1], status_code=401)

        bot_response = self.client.get(reverse("telegram-bot-detail", args=[self.bot.pk]))
        self.assertEqual(bot_response.status_code, 200)
        self.assertNotIn("admin_chat_ids", bot_response.json())
        self.assertNotIn("support_settings", bot_response.json())
        self.client.force_login(self.staff)
        session = self.client.get(self.session_url).json()
        self.assertFalse(session["authenticated"])
        self.assertEqual(self.client.get(self.settings_url).status_code, 403)
        self.assertEqual(self.store([], session["csrf_token"]).status_code, 403)
        self.assertEqual(BotSupportSettings.objects.get().admin_chat_ids, self.CHAT_IDS)

    @override_settings(DEBUG=True, BOT_LOCAL_SUPPORT_SETTINGS=True, ALLOWED_HOSTS=["127.0.0.1", "[::1]"])
    def test_loopback_development_can_read_and_save_without_a_login(self):
        headers = {"HTTP_HOST": "127.0.0.1:2000", "REMOTE_ADDR": "127.0.0.1"}
        session = self.client.get(self.session_url, **headers).json()
        self.assertFalse(session["authenticated"])
        self.assertTrue(session["local_access"])
        self.assertTrue(self.client.get(
            self.session_url, HTTP_HOST="[::1]:2000", REMOTE_ADDR="::1",
        ).json()["local_access"])
        self.assertEqual(self.client.get(self.settings_url, **headers).json(), {
            "admin_chat_ids": [], "telegram_bot_id": "123",
        })

        payload = {"admin_chat_ids": self.CHAT_IDS, "telegram_bot_id": "123"}
        origin = "http://127.0.0.1:2000"
        rejected = self.client.put(self.settings_url, payload, content_type="application/json", HTTP_ORIGIN=origin, **headers)
        self.assertEqual(rejected.status_code, 403)
        headers["HTTP_X_CSRFTOKEN"] = session["csrf_token"]
        wrong_origin = self.client.put(
            self.settings_url, payload, content_type="application/json", HTTP_ORIGIN="http://127.0.0.1:2001", **headers,
        )
        self.assertEqual(wrong_origin.status_code, 403)
        self.assertFalse(BotSupportSettings.objects.exists())
        saved = self.client.put(self.settings_url, payload, content_type="application/json", HTTP_ORIGIN=origin, **headers)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(self.client.get(self.settings_url, **headers).json(), payload)
        self.assertNotIn("sessionid", self.client.cookies)

    @override_settings(DEBUG=True, BOT_LOCAL_SUPPORT_SETTINGS=True, ALLOWED_HOSTS=["127.0.0.1", "console.example.test"])
    def test_loopback_access_rejects_external_hosts_peers_and_proxies(self):
        local = {"HTTP_HOST": "127.0.0.1:2000", "REMOTE_ADDR": "127.0.0.1"}
        for request_data in (
            {"HTTP_HOST": "console.example.test"}, {"REMOTE_ADDR": "192.0.2.10"},
            {"HTTP_FORWARDED": "for=192.0.2.10"}, {"HTTP_X_FORWARDED_FOR": "127.0.0.1"},
            {"HTTP_X_FORWARDED_PORT": "443"}, {"HTTP_CF_CONNECTING_IP": "192.0.2.10"},
            {"HTTP_TRUE_CLIENT_IP": "192.0.2.10"}, {"HTTP_X_REAL_IP": "192.0.2.10"},
        ):
            with self.subTest(request_data=request_data):
                headers = {**local, **request_data}
                self.assertFalse(self.client.get(self.session_url, **headers).json()["local_access"])
                self.assertEqual(self.client.get(self.settings_url, **headers).status_code, 401)

        with override_settings(DEBUG=False):
            self.assertFalse(self.client.get(self.session_url, **local).json()["local_access"])
            self.assertEqual(self.client.get(self.settings_url, **local).status_code, 401)
        with override_settings(BOT_LOCAL_SUPPORT_SETTINGS=False):
            self.assertFalse(self.client.get(self.session_url, **local).json()["local_access"])
            self.assertEqual(self.client.get(self.settings_url, **local).status_code, 401)

    @override_settings(ALLOWED_HOSTS=["127.0.0.1"])
    def test_login_logout_and_settings_require_same_origin_csrf(self):
        host = {"HTTP_HOST": "127.0.0.1:2000"}
        same_origin = {**host, "HTTP_ORIGIN": "http://127.0.0.1:2000"}
        other_origin = {**host, "HTTP_ORIGIN": "http://127.0.0.1:2001"}
        response = self.client.get(self.session_url, **host)
        self.assertFalse(response.json()["authenticated"])
        self.assertIn("no-store", response["Cache-Control"])
        original_csrf = response.json()["csrf_token"]
        credentials = {"username": self.admin.username, "password": self.PASSWORD}
        rejected = self.client.post(self.session_url, credentials, content_type="application/json", **same_origin)
        self.assertEqual(rejected.status_code, 403)
        denied = self.client.post(
            self.session_url, {**credentials, "username": self.staff.username}, content_type="application/json",
            HTTP_X_CSRFTOKEN=original_csrf, **same_origin,
        )
        self.assertEqual(denied.status_code, 403)
        valid_csrf = self.login(**same_origin)
        payload = {"admin_chat_ids": self.CHAT_IDS, "telegram_bot_id": "123"}
        stale = self.client.put(
            self.settings_url, payload, content_type="application/json", HTTP_X_CSRFTOKEN=original_csrf, **same_origin,
        )
        self.assertEqual(stale.status_code, 403)
        wrong_origin = self.client.put(
            self.settings_url, payload, content_type="application/json", HTTP_X_CSRFTOKEN=valid_csrf, **other_origin,
        )
        self.assertEqual(wrong_origin.status_code, 403)
        self.assertFalse(BotSupportSettings.objects.exists())
        saved = self.client.put(
            self.settings_url, payload, content_type="application/json", HTTP_X_CSRFTOKEN=valid_csrf, **same_origin,
        )
        self.assertEqual(saved.status_code, 200)
        self.assertIn("no-store", saved["Cache-Control"])
        self.assertEqual(self.client.delete(self.session_url, **same_origin).status_code, 403)
        logged_out = self.client.delete(self.session_url, HTTP_X_CSRFTOKEN=valid_csrf, **same_origin)
        self.assertEqual(logged_out.status_code, 200)
        self.assertFalse(logged_out.json()["authenticated"])
        self.assertEqual(self.client.get(self.settings_url, **same_origin).status_code, 401)

    @override_settings(ALLOWED_HOSTS=["127.0.0.1"])
    def test_support_session_can_start_and_edit_bot_with_the_csrf_cookie_value(self):
        headers = {"HTTP_HOST": "127.0.0.1:2000", "HTTP_ORIGIN": "http://127.0.0.1:2000"}
        self.login(**headers)
        bot_url = reverse("telegram-bot-detail", args=[self.bot.pk])
        rejected = self.client.patch(bot_url, {"enabled": True}, content_type="application/json", **headers)
        self.assertEqual(rejected.status_code, 403)

        headers["HTTP_X_CSRFTOKEN"] = self.client.cookies["csrftoken"].value
        for changes in ({"enabled": True}, {"name": "已编辑的测试机器人"}):
            with self.subTest(changes=changes):
                saved = self.client.patch(bot_url, changes, content_type="application/json", **headers)
                self.assertEqual(saved.status_code, 200, saved.content)
        self.bot.refresh_from_db()
        self.assertTrue(self.bot.enabled)
        self.assertEqual(self.bot.name, "已编辑的测试机器人")

    @patch("botcore.bot.transport.TelegramBotAPITransport._request")
    def test_save_uses_current_credential_identity_and_preserves_exact_chat_ids(self, telegram_request):
        csrf_token = self.login()
        self.assertEqual(self.client.get(self.settings_url).json(), {"admin_chat_ids": [], "telegram_bot_id": "123"})
        repeated_ids = [*self.CHAT_IDS, self.CHAT_IDS[0]]
        saved = {"admin_chat_ids": self.CHAT_IDS, "telegram_bot_id": "123"}
        self.assertEqual(self.store(repeated_ids, csrf_token).json(), saved)
        settings = BotSupportSettings.objects.get(bot=self.bot)
        self.assertEqual(settings.telegram_bot_id, 123)
        self.assertNotEqual(settings.telegram_bot_id, self.bot.telegram_id)
        self.assertEqual(settings.admin_chat_ids, self.CHAT_IDS)

        bots = TelegramBot.objects.filter(pk=self.bot.pk)
        bots.update(token_ciphertext=encrypt_text("123:rotated-token"))
        self.assertEqual(self.client.get(self.settings_url).json(), saved)
        self.assertEqual(self.store(self.CHAT_IDS, csrf_token).status_code, 200)

        new_id = "9223372036854775807"
        bots.update(token_ciphertext=encrypt_text(f"{new_id}:replacement-token"))
        current = self.client.get(self.settings_url).json()
        self.assertEqual(current, {"admin_chat_ids": [], "telegram_bot_id": new_id})
        self.assertEqual(self.store(["432"], csrf_token).status_code, 409)
        self.assertEqual(self.store([], csrf_token).status_code, 409)
        settings.refresh_from_db()
        self.assertEqual(settings.telegram_bot_id, 123)
        self.assertEqual(settings.admin_chat_ids, self.CHAT_IDS)

        self.assertEqual(
            self.store(["432"], csrf_token, current["telegram_bot_id"]).json(),
            {"admin_chat_ids": ["432"], "telegram_bot_id": new_id},
        )
        settings.refresh_from_db()
        self.assertEqual(settings.telegram_bot_id, int(new_id))
        self.assertEqual(settings.admin_chat_ids, ["432"])
        self.assertEqual(BotSupportSettings.objects.count(), 1)

        other_bot = TelegramBot.objects.create(name="另一个测试机器人")
        other_url = reverse("private-support-settings", args=[other_bot.pk])
        self.assertEqual(self.client.get(other_url).json(), {"admin_chat_ids": [], "telegram_bot_id": None})
        telegram_request.assert_not_called()

    def test_invalid_ids_cannot_modify_settings_but_empty_list_can_clear_without_token(self):
        csrf_token = self.login()
        settings = BotSupportSettings.objects.create(bot=self.bot, telegram_bot_id=123, admin_chat_ids=self.CHAT_IDS)
        for malformed in (
            "431", None, [True], [431], ["0"], ["-1"], ["+4"], ["004"], [" 431 "], ["٤٣١"],
            ["9223372036854775808"],
        ):
            with self.subTest(value=malformed):
                self.assertEqual(self.store(malformed, csrf_token).status_code, 400)
        rogue = self.client.put(
            self.settings_url, {"admin_chat_ids": ["431"], "telegram_bot_id": 1},
            content_type="application/json", HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(rogue.status_code, 400)
        missing_identity = self.client.put(
            self.settings_url, {"admin_chat_ids": ["431"]}, content_type="application/json", HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(missing_identity.status_code, 400)

        TelegramBot.objects.filter(pk=self.bot.pk).update(token_ciphertext="")
        blank_settings = {"admin_chat_ids": [], "telegram_bot_id": None}
        self.assertEqual(self.client.get(self.settings_url).json(), blank_settings)
        self.assertEqual(self.store([], csrf_token).status_code, 409)
        self.assertEqual(self.store(["432"], csrf_token, None).status_code, 400)
        settings.refresh_from_db()
        self.assertEqual(settings.admin_chat_ids, self.CHAT_IDS)
        self.assertEqual(self.store([], csrf_token, None).json(), blank_settings)
        self.assertFalse(BotSupportSettings.objects.exists())
        self.assertEqual(self.store([], csrf_token, None).status_code, 200)
