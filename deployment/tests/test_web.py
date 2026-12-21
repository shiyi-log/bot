import tempfile
import tomllib
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from bot_deploy.releases import Release, ReleaseError
from bot_deploy.state import State
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.test import Client, TestCase, override_settings

DEPLOYMENT_URL = "/api/deployment/"
SESSION_URL = "/api/deployment/session/"
JOBS_URL = "/api/deployment/jobs/"
HEALTH_URL = "/deployment-health/"
JSON = "application/json"


@override_settings(ROOT_URLCONF="bot_deploy.operator")
class OperatorWebTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.operator = User.objects.create_superuser("release-admin", password="test-password")
        cls.staff = User.objects.create_user("staff", password="test-password", is_staff=True)
        cls.inactive = User.objects.create_superuser("inactive", password="test-password", is_active=False)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = State(Path(temporary.name))
        self.state.initialize()
        (self.state.releases / "0.8.1").mkdir()
        self.state.activate("0.8.1")
        self.enterContext(patch.dict("os.environ", BOT_DEPLOY_ROOT=temporary.name))
        self.source = self.enterContext(patch("bot_deploy.operator.ReleaseSource", autospec=True)).return_value
        current = Release("0.8.1", "a" * 40, "b" * 64)
        self.source.latest.return_value = replace(current, version="0.8.2")
        self.source.versions.return_value = [replace(current, version="0.8.0"), current]

    def test_unauthorized_reads_do_not_disclose_state_or_fetch_catalog(self):
        for account, jobs_status in ((None, 401), (self.staff, 403), (self.inactive, 401)):
            with self.subTest(account=account):
                self.client.logout()
                if account:
                    self.client.force_login(account)
                response = self.client.get(DEPLOYMENT_URL, HTTP_AUTHORIZATION="Bearer local-starter")
                self.assertEqual(response.status_code, 200)
                self.assertIn("no-store", response["Cache-Control"])
                payload = response.json()
                self.assertTrue(payload.pop("csrf_token"))
                self.assertEqual(
                    payload,
                    {
                        "authenticated": False,
                        "current_version": None,
                        "upgrade_version": None,
                        "rollback_versions": [],
                        "upgrade_error": None,
                        "rollback_error": None,
                        "job": None,
                    },
                )
                self.assertEqual(self.client.get(JOBS_URL).status_code, jobs_status)
                self.assertEqual(self.client.post(JOBS_URL).status_code, jobs_status)
        self.source.latest.assert_not_called()
        self.source.versions.assert_not_called()
        self.assertIsNone(self.state.job())

    def test_session_requires_csrf_and_rotates_csrf_on_login(self):
        browser = Client(enforce_csrf_checks=True)
        credentials = {"username": "release-admin", "password": "test-password"}
        bootstrap = browser.get(DEPLOYMENT_URL)
        original_token = bootstrap.json()["csrf_token"]
        self.assertEqual(browser.post(SESSION_URL, credentials, content_type=JSON).status_code, 403)
        response = browser.post(SESSION_URL, credentials, content_type=JSON, HTTP_X_CSRFTOKEN=original_token)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        new_token = response.json()["csrf_token"]
        self.assertEqual(browser.delete(SESSION_URL, HTTP_X_CSRFTOKEN=original_token).status_code, 403)
        self.assertTrue(browser.get(DEPLOYMENT_URL).json()["authenticated"])
        self.assertEqual(browser.delete(SESSION_URL, HTTP_X_CSRFTOKEN=new_token).status_code, 204)
        self.assertEqual(browser.get(JOBS_URL).status_code, 401)
        self.assertFalse(browser.get(DEPLOYMENT_URL).json()["authenticated"])

    def test_bad_credentials_staff_and_inactive_accounts_cannot_open_operator_session(self):
        browser = Client(enforce_csrf_checks=True)
        token = browser.get(DEPLOYMENT_URL).json()["csrf_token"]
        for username, password in (
            ("release-admin", "wrong"),
            ("staff", "test-password"),
            ("inactive", "test-password"),
        ):
            with self.subTest(username=username):
                response = browser.post(
                    SESSION_URL,
                    {"username": username, "password": password},
                    content_type=JSON,
                    HTTP_X_CSRFTOKEN=token,
                )
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json(), {"detail": "账号或密码无效，或账号没有版本管理权限。"})
                self.assertFalse(browser.get(DEPLOYMENT_URL).json()["authenticated"])

    def test_managed_login_shares_the_backoffice_attempt_budget(self):
        browser = Client(enforce_csrf_checks=True)
        credentials = {"username": "release-admin", "password": "synthetic-test-password"}
        with override_settings(
            BOT_BACKOFFICE_REQUIRE_AUTH=True, BOT_LOGIN_RATE_LIMIT_PATH=self.state.root / "login-throttle.sqlite3",
        ), patch("botcore.api.login_rate_limit.ACCOUNT_LIMIT", 1), patch(
            "botcore.api.login_rate_limit.time", return_value=60,
        ), patch("django.contrib.auth.forms.authenticate", return_value=None) as authenticate:
            token = browser.get(DEPLOYMENT_URL).json()["csrf_token"]
            self.assertEqual(browser.post(
                "/api/backoffice/session/", credentials, content_type=JSON, HTTP_X_CSRFTOKEN=token,
            ).status_code, 403)
            blocked = browser.post(SESSION_URL, credentials, content_type=JSON, HTTP_X_CSRFTOKEN=token)
            self.assertEqual(blocked.status_code, 429)
            self.assertEqual(blocked["Retry-After"], "60")
            self.assertFalse(browser.get(DEPLOYMENT_URL).json()["authenticated"])
            authenticate.assert_called_once()

    def test_operators_receive_installed_version_and_release_options(self):
        self.client.force_login(self.operator)
        page = self.client.get(DEPLOYMENT_URL).json()
        self.assertTrue(page["authenticated"])
        self.assertEqual(page["current_version"], "0.8.1")
        self.assertEqual(page["upgrade_version"], "0.8.2")
        self.assertEqual(page["rollback_versions"], ["0.8.0"])
        self.assertIsNone(page["job"])

    def test_only_confirmed_csrf_protected_json_creates_one_job(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.operator)
        token = browser.get(DEPLOYMENT_URL).json()["csrf_token"]
        self.source.latest.reset_mock()
        self.source.versions.reset_mock()
        change = {
            "action": "upgrade",
            "source_version": "0.8.1",
            "target_version": "0.8.2",
            "confirm": True,
        }
        self.assertEqual(browser.post(JOBS_URL, change, content_type=JSON).status_code, 403)
        headers = {"HTTP_X_CSRFTOKEN": token}
        for body in ({**change, "confirm": "true"}, {**change, "target_version": ["0.8.2"]}, "{"):
            with self.subTest(body=body):
                self.assertEqual(browser.post(JOBS_URL, body, content_type=JSON, **headers).status_code, 400)
                self.assertIsNone(self.state.job())
        stale = {**change, "source_version": "0.8.0"}
        self.assertEqual(browser.post(JOBS_URL, stale, content_type=JSON, **headers).status_code, 409)
        with self.state.reserve_handoff("0.8.1"):
            self.assertEqual(browser.post(JOBS_URL, change, content_type=JSON, **headers).status_code, 409)
            self.assertEqual(browser.get(JOBS_URL).json(), {"current_version": "0.8.1", "job": None})
        response = browser.post(JOBS_URL, change, content_type=JSON, **headers)
        self.assertEqual(response.status_code, 202)
        job = asdict(self.state.job())
        self.assertEqual(response.json(), {"job": job})
        self.assertEqual(browser.post(JOBS_URL, change, content_type=JSON, **headers).status_code, 409)
        status = browser.get(JOBS_URL)
        self.assertEqual(status.json(), {"current_version": "0.8.1", "job": job})
        self.assertIn("no-store", status["Cache-Control"])
        self.assertEqual(browser.get(DEPLOYMENT_URL).json()["job"], job)
        self.source.latest.assert_not_called()
        self.source.versions.assert_not_called()

    def test_catalog_endpoints_fail_independently(self):
        self.client.force_login(self.operator)
        self.source.latest.side_effect = ReleaseError("offline")
        page = self.client.get(DEPLOYMENT_URL).json()
        self.assertEqual(page["upgrade_error"], "暂时无法查询 Fuwu 稳定版本。")
        self.assertIsNone(page["upgrade_version"])
        self.assertEqual(page["rollback_versions"], ["0.8.0"])
        self.assertIsNone(page["rollback_error"])

    def test_legacy_bookmarks_redirect_to_vben(self):
        for route in ("/operator/", "/operator/login/", "/operator/releases/", "/operator/logout/"):
            with self.subTest(route=route):
                self.assertRedirects(
                    self.client.get(route),
                    "/version-management/#/admin/releases",
                    fetch_redirect_response=False,
                )
                self.assertEqual(self.client.post(route).status_code, 405)
        self.assertIsNone(self.state.job())

    def test_health_checks_the_running_release_and_real_database(self):
        with (Path(settings.BASE_DIR) / "pyproject.toml").open("rb") as metadata:
            expected_version = tomllib.load(metadata)["project"]["version"]
        with self.assertNumQueries(1):
            response = self.client.get(HEALTH_URL)
        self.assertEqual(response.json(), {"status": "ok", "version": expected_version})
        self.assertIn("no-store", response["Cache-Control"])
        with patch("bot_deploy.operator.TelegramBot.objects.exists", side_effect=DatabaseError):
            response = self.client.get(HEALTH_URL)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})
