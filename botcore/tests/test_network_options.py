"""使用合成管理员、节点与目标，验证连接配置的授权、脱敏、热更新和并发边界。"""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connections
from django.test import TestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient

from botcore.models import ModuleSwitch, NetworkOption
from botcore.network_options import notice_targets, pending_connection, save_option, smtp_settings
from botcore.private_notices.providers import DeliveryError, normalize_target, send_notice
from botcore.tron.freeze_config import pending_url


ROOT = "/api/network-options/"
NODE = "https://node.example.test/fixture-path"
FIRST = "offline-node-value"
SECOND = "new-offline-value"
ALIAS = "offline_target_example"
EMAIL = "recipient@example.org"
WEBHOOK = "https://inbox.example.test/offline-hook?key=example"
SMTP = {
    "host": "mail.example.test", "port": 465, "sender": "sender@example.org",
    "user": "offline-user", "password": "synthetic-passphrase",
}
ENVIRONMENT = {
    "TRON_PENDING_API_URL": NODE, "TRON_PENDING_API_KEY": FIRST, "TRON_PENDING_API_ALLOWED_HOSTS": "node.example.test",
    "PRIVATE_NOTICE_EMAILS": json.dumps({ALIAS: EMAIL}), "PRIVATE_NOTICE_WEBHOOKS": json.dumps({ALIAS: WEBHOOK}),
    "PRIVATE_NOTICE_SMTP_HOST": SMTP["host"], "PRIVATE_NOTICE_SMTP_PORT": "465", "PRIVATE_NOTICE_SMTP_FROM": SMTP["sender"],
    "PRIVATE_NOTICE_SMTP_USER": SMTP["user"], "PRIVATE_NOTICE_SMTP_PASSWORD": SMTP["password"],
}


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
class NetworkOptionsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("network-options-admin")

    def setUp(self):
        self.enterContext(patch.dict(os.environ, ENVIRONMENT))
        self.client = APIClient()
        self.client.force_login(self.admin)

    def masked(self, value):
        for secret in (FIRST, SECOND, ALIAS, EMAIL, WEBHOOK, "fixture-path", SMTP["user"], SMTP["password"], SMTP["sender"]):
            self.assertNotIn(secret, str(value))

    def read(self):
        response = self.client.get(ROOT)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.masked(response.content)
        return {row["key"]: row for row in response.json()["options"]}

    def update(self, key, data, expected=200):
        response = self.client.patch(ROOT + key + "/", data, format="json")
        self.assertEqual(response.status_code, expected, response.status_code)
        self.masked(response.content)
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()

    def test_inherited_config_is_never_written_by_reads_or_disclosed(self):
        options = self.read()
        self.assertEqual(set(options), {"pending", "smtp", "email", "webhook"})
        self.assertTrue(all(row["source"] == "environment" and not row["version"] and row["configured"]
                            and not row["invalid"] for row in options.values()))
        self.assertTrue(options["pending"]["api_key_configured"])
        self.assertTrue(options["pending"]["url_configured"])
        self.assertEqual(options["smtp"]["port"], 465)
        self.assertEqual(options["email"]["count"], 1)
        self.assertEqual(options["webhook"]["count"], 1)
        self.assertEqual(pending_connection(), (NODE, FIRST))
        self.assertEqual(smtp_settings(), SMTP)
        self.assertEqual(notice_targets("email"), {ALIAS: EMAIL})
        self.assertFalse(NetworkOption.objects.exists())

    def test_inherited_notice_mapping_keeps_valid_targets_when_legacy_has_bad_entries(self):
        with patch.dict(os.environ, {
            "PRIVATE_NOTICE_EMAILS": json.dumps({
                ALIAS: EMAIL, "bad alias": "not-an-email",
            }),
            "PRIVATE_NOTICE_WEBHOOKS": json.dumps({
                ALIAS: WEBHOOK, "bad alias": "http://insecure.example.test",
            }),
        }):
            self.assertEqual(notice_targets("email"), {ALIAS: EMAIL})
            self.assertEqual(notice_targets("webhook"), {ALIAS: WEBHOOK})

    def test_large_inherited_mappings_keep_old_bindings_but_new_writes_are_limited(self):
        for key, address, transport in (("email", EMAIL, "_send_email"), ("webhook", WEBHOOK, "_post")):
            with self.subTest(key=key):
                bound = normalize_target(key, ALIAS)
                first = {f"offline_target_{i:04d}": address for i in range(500)}
                targets = {**first, ALIAS: address}
                with patch.dict(os.environ, {f"PRIVATE_NOTICE_{key.upper()}S": json.dumps(targets)}), \
                        patch("botcore.private_notices.providers.network_enabled", return_value=True), \
                        patch(f"botcore.private_notices.providers.{transport}") as send:
                    self.assertEqual(self.read()[key]["count"], 501)
                    self.update(key, {"version": 0, "targets": targets}, 400)
                    self.assertEqual(notice_targets(key), targets)
                    send_notice(channel=key, target=bound, title="示例", body="测试", event_id="test")
                    send.assert_called_once()
                    self.assertEqual(send.call_args.args[0], address)
                    saved = self.update(key, {"version": 0, "targets": first})
                    self.assertEqual(saved["count"], 500)
                    self.assertNotIn(ALIAS, notice_targets(key))

    def test_pending_rotation_keeps_one_snapshot_and_stale_writes_conflict(self):
        saved = self.update("pending", {"version": 0, "api_key": SECOND})
        self.assertEqual(saved["version"], 1)
        self.assertEqual(saved["source"], "database")
        self.assertTrue(NetworkOption.objects.get().ciphertext.startswith("fernet:"))
        self.masked(NetworkOption.objects.get().ciphertext)
        self.update("pending", {"version": 0, "api_key": FIRST}, 409)
        self.assertEqual(pending_connection(), (NODE, SECOND))
        self.update("pending", {"version": 1, "url": "http://127.0.0.1:8090"}, 400)
        self.assertEqual(pending_url(), NODE)
        self.update("pending", {"version": 1, "url": "http://127.0.0.1:8090", "api_key": ""})
        self.assertEqual(pending_connection(), ("http://127.0.0.1:8090", ""))
        self.assertEqual(LogEntry.objects.count(), 2)
        self.masked(list(LogEntry.objects.values()))
        self.assertTrue(all(entry.user_id == self.admin.pk for entry in LogEntry.objects.all()))

    def test_validate_complete_snapshot_before_commit(self):
        for key, changes in [
            ("pending", {"url": "https://different.example.test", "api_key": ""}),
            ("pending", {"url": NODE + "?key=value", "api_key": ""}),
            ("pending", {"url": "https://username@node.example.test", "api_key": ""}),
            ("pending", {"url": "http://public.example.test", "api_key": ""}),
            ("pending", {"allowed_hosts": "node.example.test:8090"}),
            ("pending", {"api_key": "not\na-header"}),
            ("pending", {"api_key": "  "}),
            ("email", {"targets": {"short": EMAIL}}),
            ("email", {"targets": {ALIAS: EMAIL + "\nCc: " + EMAIL}}),
            ("webhook", {"targets": {ALIAS: WEBHOOK.replace("https://", "http://")}}),
            ("webhook", {"targets": {ALIAS: WEBHOOK + "#fragment"}}),
            ("webhook", {"targets": {}}),
            ("webhook", {"targets": {ALIAS: None}}),
            ("smtp", {"host": "smtp.example.org"}), ("smtp", {"user": "new"}),
            ("smtp", {"port": False}), ("smtp", {"port": 65536, **{k: SMTP[k] for k in ("user", "sender", "password")}}),
            ("smtp", {"host": "https://smtp.example.org", **{k: SMTP[k] for k in ("user", "sender", "password")}}),
            ("smtp", {"sender": "bad address"}), ("smtp", {"password": ""}),
            ("pending", {"clear": 1}), ("smtp", {"clear": True, "user": "other"}), ("email", {"token": ALIAS}),
        ]:
            with self.subTest(key=key):
                self.update(key, {"version": 0, **changes}, 400)
        for body in ([], {}, {"version": 0}, {"version": True, "clear": True}, {"version": -1, "clear": True}):
            self.update("email", body, 400)
        duplicate = '{"version":0,"targets":{"' + ALIAS + '":"first@example.org","' + ALIAS + '":"' + EMAIL + '"}}'
        response = self.client.patch(ROOT + "email/", duplicate, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.masked(response.content)
        self.assertFalse(NetworkOption.objects.exists())
        self.assertFalse(LogEntry.objects.exists())

    def test_first_setup_from_empty_environment_allows_optional_key_and_default_smtp_port(self):
        with patch.dict(os.environ, {key: "" for key in ENVIRONMENT}):
            self.assertTrue(all(not item["configured"] for item in self.read().values()))
            created = self.update("pending", {
                "version": 0, "url": NODE, "allowed_hosts": "Node.Example.Test, node.example.test",
            })
            self.assertFalse(created["api_key_configured"])
            self.assertEqual(created["allowed_hosts"], "node.example.test")
            self.update("smtp", {"version": 0, **{k: v for k, v in SMTP.items() if k != "port"}})
            for key, address in (("email", EMAIL), ("webhook", WEBHOOK)):
                self.update(key, {"version": 0, "targets": {ALIAS: address}})
        self.assertEqual(pending_connection(), (NODE, ""))
        self.assertEqual(smtp_settings(), SMTP)
        self.assertEqual(notice_targets("email"), {ALIAS: EMAIL})
        self.assertEqual(notice_targets("webhook"), {ALIAS: WEBHOOK})
        self.masked(list(NetworkOption.objects.values()))
        self.masked(list(LogEntry.objects.values()))

    def test_legacy_settings_off_keeps_only_authorized_known_options_editable(self):
        ModuleSwitch.objects.create(key="settings", enabled=False)
        self.update("unknown", {"version": 0, "clear": True}, 404)
        self.assertTrue(self.read()["smtp"]["configured"])
        self.assertFalse(NetworkOption.objects.exists())
        saved = self.update("smtp", {"version": 0, "clear": True})
        self.assertFalse(saved["configured"])
        self.assertEqual(self.read()["smtp"], saved)
        self.assertFalse(ModuleSwitch.objects.get(pk="settings").enabled)
        self.client.logout()
        self.update("smtp", {"version": 1, **SMTP}, 401)
        self.assertEqual(NetworkOption.objects.get(pk="smtp").version, 1)

    def test_clear_survives_environment_and_unreadable_rows_do_not_resurrect_old_targets(self):
        for key in ("pending", "webhook", "email", "smtp"):
            row = self.update(key, {"version": 0, "clear": True})
            self.assertFalse(row["configured"])
            self.assertFalse(row["invalid"])
            self.assertEqual(self.read()[key], row)
        self.assertEqual(pending_connection(), ("", ""))
        self.assertEqual(smtp_settings(), {})
        self.assertEqual(notice_targets("email"), {})
        self.assertEqual(notice_targets("webhook"), {})
        NetworkOption.objects.filter(pk="smtp").update(ciphertext="fernet:invalid")
        self.assertTrue(self.read()["smtp"]["invalid"])
        self.assertEqual(smtp_settings(), {})
        self.update("smtp", {"version": 1, "password": SECOND}, 400)
        self.update("smtp", {"version": 1, **SMTP})
        self.assertEqual(smtp_settings(), SMTP)

    def test_new_mapping_invalidates_old_binding_and_smtp_reloads_without_a_restart(self):
        with patch("botcore.private_notices.providers.network_enabled", return_value=True), \
                patch("botcore.private_notices.providers._post") as post, \
                patch("botcore.private_notices.providers.smtplib.SMTP_SSL") as smtp:
            original = normalize_target("webhook", ALIAS)
            self.update("webhook", {"version": 0, "targets": {ALIAS: WEBHOOK + "2"}})
            with self.assertRaises(DeliveryError) as error:
                send_notice(channel="webhook", target=original, title="示例", body="测试", event_id="test")
            self.assertEqual(error.exception.code, "invalid_target")
            post.assert_not_called()
            self.update("smtp", {"version": 0, "password": SECOND})
            target = normalize_target("email", ALIAS)
            send_notice(channel="email", target=target, title="示例", body="测试", event_id="test")
            smtp.return_value.login.assert_called_once_with(SMTP["user"], SECOND)
            self.assertEqual(smtp.return_value.send_message.call_count, 1)

    def test_session_staff_csrf_and_permissions_are_rechecked(self):
        self.client.logout()
        self.assertEqual(self.client.get(ROOT).status_code, 401)
        with override_settings(DEBUG=True, BOT_BACKOFFICE_REQUIRE_AUTH=False):
            self.update("pending", {"version": 0, "clear": True}, 401)
        restricted = get_user_model().objects.create_user("restricted", is_superuser=True, is_staff=False)
        self.client.force_login(restricted)
        self.assertEqual(self.client.get(ROOT).status_code, 403)
        self.update("email", {"version": 0, "clear": True}, 403)
        with self.assertRaises(PermissionDenied):
            save_option("pending", 0, {"clear": True}, operator_id=restricted.pk)
        self.client = APIClient(enforce_csrf_checks=True)
        self.client.force_login(self.admin)
        self.update("webhook", {"version": 0, "clear": True}, 403)
        self.assertFalse(NetworkOption.objects.exists())

    def test_failed_audit_does_not_publish_partial_credentials(self):
        with patch.object(LogEntry.objects, "log_actions", side_effect=DatabaseError("offline")):
            self.update("smtp", {"version": 0, "password": SECOND}, 503)
        self.assertFalse(NetworkOption.objects.exists())
        self.assertEqual(smtp_settings(), SMTP)


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
class NetworkOptionConcurrencyTests(TransactionTestCase):
    def test_two_operators_cannot_overwrite_the_same_version(self):
        clients = []
        for username in ("first", "second"):
            client = APIClient()
            client.force_login(get_user_model().objects.create_superuser(username))
            clients.append(client)
        barrier = Barrier(2, timeout=15)

        def save(index):
            try:
                barrier.wait()
                return clients[index].patch(ROOT + "email/", {
                    "version": 0, "targets": {ALIAS: f"target{index}@example.org"},
                }, format="json").status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(save, (0, 1)))
        self.assertEqual(outcomes.count(200), 1)
        self.assertIn(outcomes[1 - outcomes.index(200)], (409, 503))
        self.assertEqual(notice_targets("email"), {ALIAS: f"target{outcomes.index(200)}@example.org"})
        self.assertEqual(LogEntry.objects.count(), 1)
        self.assertEqual(clients[0].patch(ROOT + "email/", {"version": 0, "clear": True}, format="json").status_code, 409)
