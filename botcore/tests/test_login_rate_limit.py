from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from stat import S_IMODE
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import BACKEND_SESSION_KEY, get_user_model
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import resolve, reverse

from botcore.api import login_rate_limit


BACKOFFICE_LOGIN = "/api/backoffice/session/"
SUPPORT_LOGIN = "/api/private-support/session/"
JSON = "application/json"


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
class LoginRateLimitTests(TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.database = directory / "login-throttle.sqlite3"
        self.enterContext(override_settings(BOT_LOGIN_RATE_LIMIT_PATH=self.database))
        self.enterContext(patch.multiple(login_rate_limit, ACCOUNT_LIMIT=2, PEER_LIMIT=3))
        self.now = 60
        self.enterContext(patch.object(login_rate_limit, "time", side_effect=lambda: self.now))

    def json_login(self, path, username, peer="192.0.2.1", **headers):
        return self.client.post(
            path, {"username": username, "password": "synthetic-test-password"},
            content_type=JSON, REMOTE_ADDR=peer, **headers,
        )

    def test_account_budget_covers_admin_backoffice_and_support_before_authentication(self):
        with patch("django.contrib.auth.forms.authenticate", return_value=None) as authenticate:
            self.assertEqual(self.json_login(BACKOFFICE_LOGIN, " ＬＩＭＩＴ ").status_code, 403)
            admin = self.client.post(
                reverse("admin:login"), {"username": "Limit", "password": "synthetic-test-password"},
                REMOTE_ADDR="192.0.2.2",
            )
            self.assertEqual(admin.status_code, 200)
            self.now += 10
            blocked = self.json_login(SUPPORT_LOGIN, "limit", peer="192.0.2.3")
            self.assertEqual(blocked.status_code, 429)
            self.assertEqual(blocked["Retry-After"], "50")
            self.assertIn("no-store", blocked["Cache-Control"])
            self.assertEqual(authenticate.call_count, 2)

            self.now = 120
            self.assertEqual(self.json_login(SUPPORT_LOGIN, "limit", peer="192.0.2.3").status_code, 403)
            self.assertEqual(authenticate.call_count, 3)

    def test_forwarded_addresses_do_not_replace_the_connection_peer(self):
        with patch("django.contrib.auth.forms.authenticate", return_value=None) as authenticate:
            for number in range(1, 4):
                self.assertEqual(self.json_login(
                    BACKOFFICE_LOGIN, f"account-{number}", HTTP_X_FORWARDED_FOR=f"198.51.100.{number}",
                ).status_code, 403)
            blocked = self.json_login(
                BACKOFFICE_LOGIN, "another-account", HTTP_X_FORWARDED_FOR="198.51.100.4",
            )
            self.assertEqual(blocked.status_code, 429)
            self.assertEqual(authenticate.call_count, 3)
            self.assertEqual(self.json_login(BACKOFFICE_LOGIN, "another-account", peer="192.0.2.2").status_code, 403)

    def test_instance_budget_is_shared_between_accounts_and_connections(self):
        with patch.object(login_rate_limit, "INSTANCE_LIMIT", 2), patch(
            "django.contrib.auth.forms.authenticate", return_value=None,
        ) as authenticate:
            for number in (1, 2):
                self.assertEqual(self.json_login(
                    BACKOFFICE_LOGIN, f"account-{number}", peer=f"192.0.2.{number}",
                ).status_code, 403)
            self.assertEqual(self.json_login(BACKOFFICE_LOGIN, "another-account", peer="192.0.2.3").status_code, 429)
            self.assertEqual(authenticate.call_count, 2)

    def test_invalid_csrf_does_not_spend_budget_and_existing_session_can_sign_out(self):
        admin = get_user_model().objects.create_superuser("rate-limit-admin", password="synthetic-test-password")
        browser = Client(enforce_csrf_checks=True)
        credentials = {"username": admin.username, "password": "synthetic-test-password"}
        with patch.object(login_rate_limit, "ACCOUNT_LIMIT", 1):
            initial = browser.get(BACKOFFICE_LOGIN)
            self.assertEqual(browser.post(BACKOFFICE_LOGIN, credentials, content_type=JSON).status_code, 403)
            self.assertFalse(self.database.exists())
            login = browser.post(
                BACKOFFICE_LOGIN, credentials, content_type=JSON, HTTP_X_CSRFTOKEN=initial.json()["csrf_token"],
            )
            self.assertEqual(login.status_code, 200)
            self.assertEqual(browser.session[BACKEND_SESSION_KEY], "django.contrib.auth.backends.ModelBackend")
            self.assertEqual(browser.post(
                BACKOFFICE_LOGIN, credentials, content_type=JSON, HTTP_X_CSRFTOKEN=login.json()["csrf_token"],
            ).status_code, 429)
            self.assertTrue(browser.get(BACKOFFICE_LOGIN).json()["authenticated"])
            self.assertEqual(browser.delete(BACKOFFICE_LOGIN, HTTP_X_CSRFTOKEN=login.json()["csrf_token"]).status_code, 200)
            self.assertFalse(browser.get(BACKOFFICE_LOGIN).json()["authenticated"])

    def test_malformed_input_keeps_validation_response(self):
        self.assertEqual(self.client.post(BACKOFFICE_LOGIN, "{", content_type=JSON).status_code, 400)
        self.assertFalse(self.database.exists())

    def test_unavailable_store_blocks_new_login_but_keeps_existing_session(self):
        self.client.force_login(get_user_model().objects.create_superuser("rate-limit-admin"))
        self.database.mkdir()
        with patch("django.contrib.auth.forms.authenticate") as authenticate:
            response = self.json_login(BACKOFFICE_LOGIN, "synthetic-private-account")
            self.assertEqual(response.status_code, 503)
            self.assertNotContains(response, "synthetic-private-account", status_code=503)
            self.assertNotContains(response, str(self.database), status_code=503)
            authenticate.assert_not_called()
        self.assertTrue(self.client.get(BACKOFFICE_LOGIN).json()["authenticated"])
        self.assertEqual(self.client.delete(BACKOFFICE_LOGIN).status_code, 200)
        self.assertFalse(self.client.get(BACKOFFICE_LOGIN).json()["authenticated"])

    def test_concurrent_sidecar_reservations_share_budget_without_persisting_raw_credentials(self):
        ready = Barrier(4, timeout=10)
        match = resolve(BACKOFFICE_LOGIN)

        def reserve(_):
            request = RequestFactory().post(
                BACKOFFICE_LOGIN, {"username": "synthetic-private-account", "password": "synthetic-test-password"},
                content_type=JSON, REMOTE_ADDR="192.0.2.1",
            )
            request.resolver_match = match
            middleware = login_rate_limit.LoginRateLimitMiddleware(lambda _: None)
            ready.wait()
            response = middleware.process_view(request, match.func, match.args, match.kwargs)
            return response.status_code if response is not None else 200

        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(reserve, range(4)))
        self.assertCountEqual(outcomes, [200, 200, 429, 429])
        self.assertEqual(S_IMODE(self.database.stat().st_mode), 0o600)
        stored = self.database.read_bytes()
        for private_value in (b"synthetic-private-account", b"synthetic-test-password", b"192.0.2.1"):
            self.assertNotIn(private_value, stored)
