from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from botcore.api.operator_access import COMMERCE_REVIEWER_GROUP, OPERATOR_GROUP, READ_ONLY_GROUP
from botcore.models import BotSettings, TelegramBot, TelegramBotButton, TronAddress


_ADDRESS = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"
_OTHER_ADDRESS = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
_DASHBOARD = "/api/dashboard/summary/"
_LIST_URLS = {
    "dashboard": _DASHBOARD,
    "bots": "/api/bots/",
    "buttons": "/api/bot-buttons/",
    "users": "/api/users/",
    "groups": "/api/groups/",
    "members": "/api/members/",
    "accounts": "/api/telegram-accounts/",
    "addresses": "/api/tron/addresses/",
    "events": "/api/tron/events/",
    "alerts": "/api/tron/alerts/",
    "logs": "/api/logs/",
    "log_settings": "/api/logs/settings/",
    "settings": "/api/settings/",
}


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True, ALLOWED_HOSTS=["127.0.0.1", "console.example.test"])
class BackofficeAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.reader = users.objects.create_user("reader")
        cls.operator = users.objects.create_user("operator")
        cls.reviewer = users.objects.create_user("reviewer", is_staff=True)
        cls.reviewer_without_staff = users.objects.create_user("reviewer-without-staff")
        cls.hybrid = users.objects.create_user("hybrid", is_staff=True)
        cls.unassigned = users.objects.create_user("unassigned", is_staff=True)
        cls.admin = users.objects.create_superuser("admin")
        for group_name, group_users in (
            (READ_ONLY_GROUP, [cls.reader]), (OPERATOR_GROUP, [cls.operator, cls.hybrid]),
            (COMMERCE_REVIEWER_GROUP, [cls.reviewer, cls.reviewer_without_staff, cls.hybrid]),
        ):
            group, _ = Group.objects.get_or_create(name=group_name)
            group.user_set.add(*group_users)
        cls.bot = TelegramBot.objects.create(name="Public bot", token_env_var="PRIVATE_LEGACY_TOKEN", clone_enabled=True)
        cls.address = TronAddress.objects.create(address=_ADDRESS, label="初始地址")

    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(BOT_LOGIN_RATE_LIMIT_PATH=directory / "login-throttle.sqlite3"))
        self.client = APIClient(HTTP_HOST="127.0.0.1")
        self.session_url = reverse("backoffice-session")
        self.bot_url = reverse("telegram-bot-detail", args=[self.bot.pk])
        self.address_url = reverse("tron-address-detail", args=[self.address.pk])

    def test_anonymous_formal_requests_do_not_read_or_write_business_state(self):
        with override_settings(DEBUG=True, BOT_LOCAL_SUPPORT_SETTINGS=True):
            response = self.client.get(self.session_url)
            self.assertFalse(response.json()["local_access"])
            for url in _LIST_URLS.values():
                with self.subTest(url=url):
                    self.assertEqual(self.client.get(url).status_code, 401)
            response = self.client.patch(self.bot_url, {"enabled": True}, format="json")
        self.assertEqual(response.status_code, 401)
        self.bot.refresh_from_db()
        self.assertFalse(self.bot.enabled)
        self.assertFalse(BotSettings.objects.exists())

    def test_resource_defaults_require_settings_permission(self):
        payload = {"tron_default_energy_threshold": "300", "tron_default_bandwidth_threshold": 0}
        for user in (self.reader, self.operator, self.reviewer):
            with self.subTest(user=user):
                self.client.force_login(user)
                response = self.client.patch(_LIST_URLS["settings"], payload, format="json")
                self.assertEqual(response.status_code, 403)
        self.assertFalse(BotSettings.objects.exists())
        self.client.force_login(self.admin)
        response = self.client.patch(_LIST_URLS["settings"], payload, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["tron_default_energy_threshold"], "300")
        self.assertEqual(response.json()["tron_default_bandwidth_threshold"], "0")

    def test_roles_match_each_read_endpoint_and_union(self):
        limited = {"dashboard", "addresses", "events", "alerts", "logs"}
        operating = limited | {"bots", "buttons", "users", "groups", "members"}
        for user, expected in (
            (self.reader, limited), (self.operator, operating), (self.reviewer, {"dashboard"}),
            (self.reviewer_without_staff, {"dashboard"}), (self.hybrid, operating),
            (self.unassigned, set()), (self.admin, set(_LIST_URLS)),
        ):
            self.client.force_login(user)
            for feature, url in _LIST_URLS.items():
                with self.subTest(user=user.username, feature=feature):
                    self.assertEqual(self.client.get(url).status_code, 200 if feature in expected else 403)

        self.client.force_login(self.hybrid)
        hybrid = self.client.get(self.session_url).json()
        self.assertTrue(hybrid["authenticated"])
        self.assertIn("commerce.review", hybrid["capabilities"])
        self.assertIn("bots.operate", hybrid["capabilities"])
        self.assertNotIn("bots.manage", hybrid["capabilities"])
        self.assertEqual(hybrid["user"]["id"], str(self.hybrid.pk))

        self.client.force_login(self.reviewer_without_staff)
        self.assertEqual(self.client.get(self.session_url).json()["capabilities"], ["dashboard.read"])
        self.assertEqual(self.client.get("/admin/botcore/shoprechargerequest/").status_code, 302)

    def test_operator_bot_fields_are_atomic_and_credential_name_is_hidden(self):
        self.client.force_login(self.operator)
        self.assertNotIn("token_env_var", self.client.get(self.bot_url).json())
        results = self.client.get(_LIST_URLS["bots"], {"search": "PRIVATE_LEGACY_TOKEN"}).json()
        self.assertEqual(results["count"], 0)
        self.assertNotIn("token_env_var", self.client.options(_LIST_URLS["bots"]).content.decode())
        for prohibited, value in (
            ("token", "1:synthetic"), ("token_env_var", "PRIVATE_REPLACEMENT"), ("clone_enabled", False),
            ("username", "changed"), ("telegram_id", 42), ("unknown", True),
        ):
            with self.subTest(field=prohibited):
                response = self.client.patch(self.bot_url, {"name": "Denied", prohibited: value}, format="json")
                self.assertEqual(response.status_code, 403)
                self.bot.refresh_from_db()
                self.assertEqual(self.bot.name, "Public bot")
                self.assertEqual(self.bot.token_env_var, "PRIVATE_LEGACY_TOKEN")
        self.assertEqual(self.client.put(self.bot_url, {"name": "Denied"}, format="json").status_code, 403)
        self.assertEqual(self.client.post(_LIST_URLS["bots"], {"name": "Denied"}, format="json").status_code, 403)
        self.assertEqual(self.client.post(f"{self.bot_url}clone/", {}, format="json").status_code, 403)
        self.assertEqual(self.client.delete(self.bot_url).status_code, 403)
        changed = self.client.patch(
            self.bot_url, {"enabled": True, "name": "Operator label", "inline_buttons_visible": False}, format="json",
        )
        self.assertEqual(changed.status_code, 200)
        self.assertNotIn("token_env_var", changed.json())
        self.bot.refresh_from_db()
        self.assertEqual(self.bot.name, "Operator label")
        self.assertTrue(self.bot.enabled)
        self.assertFalse(self.bot.inline_buttons_visible)

        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.bot_url).json()["token_env_var"], "PRIVATE_LEGACY_TOKEN")
        results = self.client.get(_LIST_URLS["bots"], {"search": "PRIVATE_LEGACY_TOKEN"}).json()
        self.assertEqual(results["count"], 1)

    def test_operator_can_manage_buttons_and_operate_tron_with_field_limits(self):
        self.client.force_login(self.operator)
        button = self.client.post(
            _LIST_URLS["buttons"], {"bot": self.bot.pk, "text": "手册", "url": "https://example.com/manual"}, format="json",
        )
        self.assertEqual(button.status_code, 201)
        button_url = reverse("telegram-bot-button-detail", args=[button.json()["id"]])
        self.assertEqual(self.client.patch(button_url, {"enabled": False}, format="json").status_code, 200)
        self.assertEqual(self.client.delete(button_url).status_code, 204)
        self.assertFalse(TelegramBotButton.objects.exists())

        response = self.client.patch(self.address_url, {"address": _OTHER_ADDRESS, "label": "Denied"}, format="json")
        self.assertEqual(response.status_code, 403)
        self.address.refresh_from_db()
        self.assertEqual((self.address.address, self.address.label), (_ADDRESS, "初始地址"))
        self.assertEqual(self.client.put(self.address_url, {"address": _ADDRESS}, format="json").status_code, 403)
        self.assertEqual(self.client.delete(self.address_url).status_code, 403)
        self.assertEqual(
            self.client.post(_LIST_URLS["addresses"], {"address": _OTHER_ADDRESS, "balance_sun": 1}, format="json").status_code,
            403,
        )
        self.assertEqual(
            self.client.post(_LIST_URLS["addresses"], {"address": _OTHER_ADDRESS, "label": "新地址"}, format="json").status_code,
            201,
        )
        self.assertEqual(
            self.client.patch(self.address_url, {"label": "新备注", "enabled": False}, format="json").status_code, 200,
        )
        self.address.refresh_from_db()
        self.assertEqual((self.address.label, self.address.enabled), ("新备注", False))

        with patch("botcore.api.tron.views.configure_tron_provider") as configure, patch(
            "botcore.api.tron.views.check_address", return_value=self.address,
        ) as check:
            configure.return_value = (object(), object())
            self.client.force_login(self.reader)
            self.assertEqual(self.client.post(f"{self.address_url}check/", {}, format="json").status_code, 403)
            configure.assert_not_called()
            check.assert_not_called()
            self.client.force_login(self.operator)
            self.assertEqual(self.client.post(f"{self.address_url}check/", {}, format="json").status_code, 200)
            configure.assert_called_once()
            check.assert_called_once()

    def test_role_removal_and_disabled_user_apply_to_existing_session(self):
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get(_LIST_URLS["bots"]).status_code, 200)
        self.operator.groups.clear()
        self.assertEqual(self.client.get(_LIST_URLS["bots"]).status_code, 403)
        self.assertFalse(self.client.get(self.session_url).json()["authenticated"])
        self.client.force_login(self.reader)
        get_user_model().objects.filter(pk=self.reader.pk).update(is_active=False)
        self.assertEqual(self.client.get(_DASHBOARD).status_code, 401)
        self.assertFalse(self.client.get(self.session_url).json()["authenticated"])

    @override_settings(CSRF_COOKIE_SECURE=True, SESSION_COOKIE_SECURE=True)
    def test_session_same_origin_csrf_login_rotation_and_logout(self):
        user = self.operator
        user.first_name = "运营"
        user.set_password("synthetic-only-password")
        user.save()
        client = Client(enforce_csrf_checks=True, HTTP_HOST="console.example.test")
        origin = "https://console.example.test"
        initial = client.get(self.session_url, secure=True)
        self.assertIn("no-store", initial["Cache-Control"])
        token = initial.json()["csrf_token"]
        self.assertFalse(initial.json()["authenticated"])
        self.assertIsNone(initial.json()["user"])
        self.assertEqual(initial.json()["capabilities"], [])
        self.assertTrue(initial.cookies["csrftoken"]["secure"])
        credentials = {"username": user.username, "password": "synthetic-only-password"}
        self.assertEqual(
            client.post(self.session_url, credentials, content_type="application/json", secure=True).status_code, 403,
        )
        options = {"secure": True, "HTTP_X_CSRFTOKEN": token, "HTTP_ORIGIN": origin}
        self.assertEqual(client.post(
            self.session_url, credentials, content_type="application/json",
            **{**options, "HTTP_ORIGIN": "https://cross-origin.example.test"},
        ).status_code, 403)
        old_cookie = client.cookies["csrftoken"].value
        signed_in = client.post(self.session_url, credentials, content_type="application/json", **options)
        self.assertEqual(signed_in.status_code, 200)
        self.assertIn("no-store", signed_in["Cache-Control"])
        self.assertTrue(signed_in.json()["authenticated"])
        self.assertEqual(signed_in.json()["user"], {"id": str(user.pk), "username": user.username, "name": "运营"})
        self.assertTrue(signed_in.cookies["sessionid"]["secure"])
        self.assertTrue(signed_in.cookies["sessionid"]["httponly"])
        self.assertNotEqual(client.cookies["csrftoken"].value, old_cookie)
        self.assertEqual(client.patch(
            self.bot_url, {"enabled": True}, content_type="application/json", **options,
        ).status_code, 403)
        options["HTTP_X_CSRFTOKEN"] = signed_in.json()["csrf_token"]
        self.assertEqual(client.patch(
            self.bot_url, {"enabled": True}, content_type="application/json", **options,
        ).status_code, 200)
        self.assertEqual(client.delete(self.session_url, secure=True).status_code, 403)
        signed_out = client.delete(self.session_url, **options)
        self.assertEqual(signed_out.status_code, 200)
        self.assertFalse(signed_out.json()["authenticated"])
        self.assertEqual(client.get(_DASHBOARD, secure=True).status_code, 401)

    def test_password_with_no_role_and_inactive_password_cannot_open_session(self):
        inactive = get_user_model().objects.create_user("inactive", password="synthetic-test", is_active=False)
        inactive.groups.add(Group.objects.get(name=OPERATOR_GROUP))
        self.unassigned.set_password("synthetic-test")
        self.unassigned.save()
        for user in (self.unassigned, inactive):
            with self.subTest(user=user.username):
                signed_in = self.client.post(
                    self.session_url, {"username": user.username, "password": "synthetic-test"}, format="json",
                )
                self.assertEqual(signed_in.status_code, 403)
                self.assertEqual(self.client.get(_DASHBOARD).status_code, 401)


@override_settings(
    BOT_BACKOFFICE_REQUIRE_AUTH=False, DEBUG=True, BOT_LOCAL_SUPPORT_SETTINGS=True,
    ALLOWED_HOSTS=["127.0.0.1", "[::1]", "console.example.test", "testserver"],
)
class BackofficeLocalCompatibilityTests(TestCase):
    def test_direct_loopback_can_use_development_capabilities_but_proxies_cannot(self):
        session_url = reverse("backoffice-session")
        for host, peer in (("127.0.0.1:2001", "127.0.0.1"), ("[::1]:2001", "::1")):
            with self.subTest(host=host):
                response = self.client.get(session_url, HTTP_HOST=host, REMOTE_ADDR=peer)
                self.assertTrue(response.json()["local_access"])
                self.assertFalse(response.json()["authenticated"])
                self.assertIn("settings.manage", response.json()["capabilities"])
                self.assertEqual(self.client.get(_DASHBOARD, HTTP_HOST=host, REMOTE_ADDR=peer).status_code, 200)
        for rejected in (
            {"HTTP_HOST": "127.0.0.1", "REMOTE_ADDR": "192.0.2.1"},
            {"HTTP_HOST": "console.example.test", "REMOTE_ADDR": "127.0.0.1"},
            {"HTTP_HOST": "127.0.0.1", "HTTP_X_FORWARDED_FOR": "127.0.0.1"},
            {"HTTP_HOST": "127.0.0.1", "HTTP_X_FORWARDED_PROTO": "https"},
            {"HTTP_HOST": "127.0.0.1", "HTTP_FORWARDED": "for=127.0.0.1"},
            {"HTTP_HOST": "testserver"},
            {"REMOTE_ADDR": "192.0.2.1"},
        ):
            with self.subTest(rejected=rejected):
                self.assertFalse(self.client.get(session_url, **rejected).json()["local_access"])
                self.assertEqual(self.client.get(_DASHBOARD, **rejected).status_code, 401)

        with override_settings(ALLOWED_HOSTS=["*"]):
            self.assertFalse(self.client.get(session_url).json()["local_access"])
            self.assertEqual(self.client.get(_DASHBOARD).status_code, 401)

    def test_local_mutations_require_csrf_and_signed_in_user_cannot_use_development_capabilities(self):
        user = get_user_model().objects.create_user("unassigned")
        client = Client(enforce_csrf_checks=True, HTTP_HOST="127.0.0.1")
        session_url = reverse("backoffice-session")
        state = client.get(session_url).json()
        self.assertTrue(state["local_access"])
        self.assertEqual(client.patch("/api/settings/", {}, content_type="application/json").status_code, 403)
        self.assertEqual(client.patch(
            "/api/settings/", {}, content_type="application/json", HTTP_X_CSRFTOKEN=state["csrf_token"],
        ).status_code, 200)
        client.force_login(user)
        self.assertFalse(client.get(session_url).json()["local_access"])
        self.assertEqual(client.get(_DASHBOARD).status_code, 403)
        get_user_model().objects.filter(pk=user.pk).update(is_active=False)
        self.assertFalse(client.get(session_url).json()["local_access"])
        self.assertEqual(client.get(_DASHBOARD).status_code, 401)
