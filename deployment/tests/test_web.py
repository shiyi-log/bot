import tempfile
import tomllib
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from bot_deploy.releases import Release, ReleaseError
from bot_deploy.state import State
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.test import Client, TestCase, override_settings

OPERATOR_URL = "/operator/releases/"
LOGIN_URL = "/operator/login/"
HEALTH_URL = "/deployment-health/"
TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "bot_deploy" / "templates"
DJANGO_TEMPLATES = [{**settings.TEMPLATES[0], "DIRS": [TEMPLATES_DIR]}]


@override_settings(ROOT_URLCONF="bot_deploy.operator", TEMPLATES=DJANGO_TEMPLATES)
class OperatorWebTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.operator = User.objects.create_superuser("release-admin", password="test-password")
        cls.staff = User.objects.create_user("staff", password="test-password", is_staff=True)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = State(Path(temporary.name))
        self.state.initialize()
        (self.state.releases / "0.8.1").mkdir()
        self.state.activate("0.8.1")
        root = patch.dict("os.environ", BOT_DEPLOY_ROOT=temporary.name)
        root.start()
        self.addCleanup(root.stop)
        source = patch("bot_deploy.operator.ReleaseSource", autospec=True)
        self.source = source.start().return_value
        self.addCleanup(source.stop)
        current = Release("0.8.1", "a" * 40, "b" * 64)
        self.source.latest.return_value = replace(current, version="0.8.2")
        self.source.versions.return_value = [replace(current, version="0.8.0"), current]

    def test_starter_identity_and_django_staff_cannot_manage_releases(self):
        response = self.client.get(OPERATOR_URL, HTTP_AUTHORIZATION="Bearer local-starter")
        self.assertRedirects(response, f"{LOGIN_URL}?next={OPERATOR_URL}")
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(OPERATOR_URL).status_code, 403)
        self.assertEqual(self.client.post(OPERATOR_URL).status_code, 403)
        self.source.latest.assert_not_called()
        self.assertIsNone(self.state.job())

    def test_superuser_login_lists_installed_version_and_release_directions(self):
        response = self.client.post(LOGIN_URL, {"username": "release-admin", "password": "test-password"})
        self.assertRedirects(response, OPERATOR_URL)
        page = self.client.get(OPERATOR_URL)
        self.assertContains(page, "<strong>0.8.1</strong>", html=True)
        self.assertContains(page, 'name="target_version" value="0.8.2"')
        self.assertContains(page, '<option value="0.8.0">0.8.0</option>', html=True)
        self.assertNotContains(page, '<option value="0.8.1">0.8.1</option>', html=True)

    def test_csrf_confirmation_and_persisted_status(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.operator)
        self.assertEqual(browser.get(OPERATOR_URL).status_code, 200)
        self.source.latest.reset_mock()
        self.source.versions.reset_mock()
        form = {
            "action": "upgrade",
            "source_version": "0.8.1",
            "target_version": "0.8.2",
            "confirm": "1",
        }
        self.assertEqual(browser.post(OPERATOR_URL, form).status_code, 403)
        form["csrfmiddlewaretoken"] = browser.cookies["csrftoken"].value
        self.assertEqual(browser.post(OPERATOR_URL, {**form, "confirm": ""}).status_code, 400)
        self.assertIsNone(self.state.job())
        response = browser.post(OPERATOR_URL, form)
        self.assertRedirects(response, OPERATOR_URL, status_code=303, fetch_redirect_response=False)
        self.assertEqual(browser.post(OPERATOR_URL, form).status_code, 409)
        job = self.state.job()
        self.assertEqual(
            browser.get(OPERATOR_URL, {"status": "1"}).json(),
            {"job": {"id": job.id, "status": "queued", "label": "等待执行"}},
        )
        self.assertContains(browser.get(OPERATOR_URL), 'data-status="queued"')
        self.source.latest.assert_not_called()
        self.source.versions.assert_not_called()

    def test_catalog_endpoints_fail_independently(self):
        self.client.force_login(self.operator)
        self.source.latest.side_effect = ReleaseError("offline")
        response = self.client.get(OPERATOR_URL)
        self.assertContains(response, "暂时无法查询 Fuwu 稳定版本")
        self.assertContains(response, '<option value="0.8.0">0.8.0</option>', html=True)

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
