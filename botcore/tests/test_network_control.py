"""运行设置端到端使用隔离库，不访问 Telegram、TRON、AWS 或通知提供方。"""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import Mock, patch
from uuid import uuid4

from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.db import DatabaseError, connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from botcore.management.commands import supervise_network_workers as supervisor
from botcore.models import (
    BroadcastDelivery, ModuleSwitch, NetworkHeartbeat, NetworkSwitch, OperationLog, TelegramBot, TelegramBroadcast,
)
from botcore.modules import ACCOUNT_LOGIN_MODULE, module_enabled
from botcore.network import NETWORKS, lock_network, network_enabled, network_enabled_strict, network_snapshot
from botcore.network_health import TTL, broadcast_ready, generation, pulse, request_generation


ROOT = "/api/network-controls/"
ENV = {f"ENABLE_{key.upper()}_NETWORK": "0" for key in NETWORKS}


def item(data, key, section="networks"):
    return next(row for row in data[section] if row["key"] == key)


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True, ENABLE_AWS_LIGHTSAIL_NETWORK=False, ENABLE_PRICE_888_NETWORK=False)
class NetworkControlTests(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ENV))
        self.admin = get_user_model().objects.create_superuser("network-test-admin")
        self.client = APIClient()
        self.client.force_login(self.admin)

    def write(self, key, enabled, version=0, **extra):
        return self.client.patch(ROOT + key + "/", dict(enabled=enabled, version=version, **extra), format="json")

    def test_existing_environment_is_inherited_and_only_a_saved_choice_overrides_it(self):
        self.assertTrue(all(not enabled and version == 0 for enabled, version in network_snapshot().values()))
        with patch.dict(os.environ, ENABLE_TELEGRAM_NETWORK="1", ENABLE_TELEGRAM_ACCOUNT_NETWORK="1"):
            self.assertTrue(lock_network("telegram"))
            response = self.client.get(ROOT)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
            body = response.json()
            self.assertTrue(body["can_manage"])
            self.assertEqual({r["key"] for r in body["networks"]}, {*NETWORKS, ACCOUNT_LOGIN_MODULE})
            self.assertEqual(item(body, "telegram")["source"], "environment")
            self.assertEqual(item(body, "telegram")["state"], "waiting")
            self.assertFalse(body["broadcast_ready"])
            self.assertFalse(body["recharge_ready"])
            self.assertTrue(item(body, ACCOUNT_LOGIN_MODULE)["enabled"])
            self.assertEqual(self.write("telegram", False).status_code, 200)
            self.assertFalse(network_enabled("telegram"))
            self.assertEqual(self.write("telegram", False).status_code, 409)
            self.assertEqual(self.write("telegram", True, 1, confirm_pending=0).status_code, 200)
        self.assertTrue(network_enabled("telegram"))
        self.assertEqual(NetworkSwitch.objects.get().version, 2)
        self.assertEqual(LogEntry.objects.filter(user=self.admin).count(), 2)
        self.assertEqual(OperationLog.objects.filter(resource="settings", status_code=200).count(), 2)

    def test_each_control_roundtrips_without_changing_other_services(self):
        for key in NETWORKS:
            extra = {"confirm_pending": 0} if key == "telegram" else {}
            on = self.write(key, True, **extra)
            self.assertEqual(on.status_code, 200)
            current = item(on.json(), key)
            self.assertEqual((current["enabled"], current["version"], current["source"]), (True, 1, "database"))
            self.assertEqual([k for k in NETWORKS if network_enabled(k)], [key])
            extra = {"confirm_recharges": 0} if key == "tron" else {}
            self.assertEqual(self.write(key, False, 1, **extra).status_code, 200)
            self.assertFalse(network_enabled(key))

    def test_versioned_login_alias_does_not_authorize_listeners(self):
        self.assertEqual(self.write(ACCOUNT_LOGIN_MODULE, True).status_code, 200)
        self.assertTrue(module_enabled(ACCOUNT_LOGIN_MODULE))
        self.assertFalse(network_enabled("telegram_account"))
        self.assertFalse(NetworkSwitch.objects.exists())
        old_path = f"/api/modules/{ACCOUNT_LOGIN_MODULE}/"
        changed = self.client.patch(old_path, {"enabled": False, "version": 1}, format="json")
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(self.write(ACCOUNT_LOGIN_MODULE, True, 1).status_code, 409)
        current = item(self.client.get(ROOT).json(), ACCOUNT_LOGIN_MODULE)
        self.assertFalse(current["enabled"])
        self.assertEqual(current["version"], 2)

    def test_host_capability_does_not_override_permissions_or_csrf(self):
        self.client.logout()
        self.assertEqual(self.client.get(ROOT).status_code, 401)
        with override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=False, DEBUG=True):
            self.assertFalse(self.client.get(ROOT).json()["can_manage"])
            self.assertIn(self.write("telegram_account", True).status_code, [401, 403])
        self.client.force_login(get_user_model().objects.create_user("not-staff", is_superuser=True))
        self.assertFalse(self.client.get(ROOT).json()["can_manage"])
        self.assertEqual(self.write("bark", True).status_code, 403)
        self.client = APIClient(enforce_csrf_checks=True)
        self.client.force_login(self.admin)
        self.assertEqual(self.write("bark", True).status_code, 403)
        ModuleSwitch.objects.create(key="settings", enabled=False)
        self.assertEqual(self.client.get(ROOT).status_code, 403)
        self.assertFalse(NetworkSwitch.objects.exists())

    def test_bad_request_invalid_version_and_conflict_cannot_mutate(self):
        self.assertEqual(self.write("environment", True).status_code, 404)
        for bad in (1, "true", None):
            self.assertEqual(self.write("bark", bad).status_code, 400)
        for bad in (True, -1, "1"):
            self.assertEqual(self.write("bark", True, bad).status_code, 400)
        self.assertEqual(self.write("telegram", True).status_code, 400)
        self.assertEqual(self.write("tron", False, confirm_recharges=False).status_code, 400)
        self.assertEqual(self.write("bark", True, extra="ignored").status_code, 400)
        with patch("botcore.network_control.active_recharges", return_value=1):
            self.assertEqual(self.write("tron", False, confirm_recharges=0).status_code, 409)
        self.assertFalse(NetworkSwitch.objects.exists())
        self.assertFalse(LogEntry.objects.exists())

    def test_pending_counts_are_confirmed_at_commit_and_exclude_cancelled_batches(self):
        bot = TelegramBot.objects.create(name="合成", enabled=True)
        batch = TelegramBroadcast.objects.create(bot=bot, request_id=uuid4(), telegram_bot_id=1000, text="合成")
        BroadcastDelivery.objects.create(broadcast=batch, chat_id=101)
        self.assertEqual(self.write("telegram", True, confirm_pending=0).status_code, 409)
        self.assertEqual(self.client.get(ROOT).json()["pending_messages"], 1)
        batch.cancelled_at = timezone.now()
        batch.save()
        self.assertEqual(self.write("telegram", True, confirm_pending=1).status_code, 409)
        self.assertEqual(self.write("telegram", True, confirm_pending=0).status_code, 200)

    def test_failed_audit_rolls_back_and_database_error_never_enables_network(self):
        with patch.object(LogEntry.objects, "log_actions", side_effect=DatabaseError):
            self.assertEqual(self.write("tron", True).status_code, 503)
        self.assertFalse(NetworkSwitch.objects.exists())
        with patch.dict(os.environ, ENABLE_TRON_NETWORK="1"), patch.object(
            NetworkSwitch.objects, "filter", side_effect=DatabaseError,
        ):
            self.assertFalse(network_enabled("tron"))
            self.assertIsNone(request_generation("tron"))
            self.assertEqual(self.client.get(ROOT).status_code, 503)
        self.assertFalse(network_enabled("unregistered"))

    def test_strict_network_read_preserves_temporary_database_errors(self):
        with patch.object(NetworkSwitch.objects, "filter", side_effect=DatabaseError("temporary")):
            self.assertFalse(network_enabled("tron"))
            with self.assertRaises(DatabaseError):
                network_enabled_strict("tron")

    def test_on_demand_status_rejects_late_completions_and_clears_obsolete_times(self):
        self.write("usdt_price", True)
        before = generation("usdt_price")
        pulse("usdt_price", generation=before)
        self.assertIsNotNone(item(self.client.get(ROOT).json(), "usdt_price")["last_success_at"])
        self.write("usdt_price", False, 1)
        body = self.write("usdt_price", True, 2).json()
        self.assertIsNone(item(body, "usdt_price")["last_success_at"])
        pulse("usdt_price", generation=before)
        pulse("usdt_price", state="error", reason="request_failed")
        current = item(self.client.get(ROOT).json(), "usdt_price")
        self.assertEqual(current["state"], "error")
        self.assertIsNone(current["last_success_at"])
        self.assertIsNotNone(current["last_error_at"])
        self.write("usdt_price", False, 3)
        self.write("usdt_price", True, 4)
        pulse("usdt_price")
        self.assertIsNone(item(self.client.get(ROOT).json(), "usdt_price")["last_error_at"])

    def test_heartbeat_is_observed_not_assumed_and_distinct_from_authorization(self):
        self.write("telegram", True, confirm_pending=0)
        pulse("run_bot")
        pulse("process_private_messages")
        self.assertTrue(broadcast_ready())
        worker = "process_private_messages"
        NetworkHeartbeat.objects.filter(pk=worker).update(heartbeat_at=timezone.now() - TTL)
        self.assertFalse(broadcast_ready())
        self.assertEqual(item(self.client.get(ROOT).json(), worker, "workers")["state"], "stale")
        pulse(worker, state="error", reason="untrusted-detail")
        row = item(self.client.get(ROOT).json(), worker, "workers")
        self.assertNotIn("untrusted", str(row))
        self.assertEqual(row["state"], "error")
        pulse(worker)
        self.assertTrue(broadcast_ready())
        self.write("telegram", False, 1)
        self.write("telegram", True, 2, confirm_pending=0)
        self.assertFalse(broadcast_ready())

    def test_disabled_network_revokes_a_fresh_running_worker_state(self):
        self.assertEqual(self.write("telegram", True, confirm_pending=0).status_code, 200)
        pulse("run_bot")
        pulse("process_private_messages")
        report = self.client.get(ROOT).json()
        self.assertEqual(item(report, "process_private_messages", "workers")["state"], "running")

        self.assertEqual(self.write("telegram", False, 1).status_code, 200)
        report = self.client.get(ROOT).json()
        worker = item(report, "process_private_messages", "workers")
        self.assertEqual(worker["state"], "stopped")
        self.assertEqual(worker["detail"], "所需网络许可已关闭")

    def test_relaunch_invalidates_broadcast_until_the_new_worker_reports_progress(self):
        self.write("telegram", True, confirm_pending=0)
        name = "process_private_messages"
        pulse(name)
        self.assertTrue(broadcast_ready())
        pool = supervisor.WorkerPool(Mock(), local_launcher=False, verbosity=1)
        child = Mock()
        child.poll.return_value = None

        def assert_waiting(worker):
            self.assertFalse(broadcast_ready())
            report = self.client.get(ROOT).json()
            self.assertFalse(report["broadcast_ready"])
            row = item(report, worker, "workers")
            self.assertEqual(row["state"], "waiting")
            self.assertIn("首次心跳", row["detail"])
            self.assertIsNone(row["heartbeat_at"])
            self.assertIsNone(item(report, "telegram")["last_success_at"])
            return child

        with patch.object(pool, "_spawn", side_effect=assert_waiting) as spawn:
            pool.reconcile({name})
            pool.reconcile({name})
            assert_waiting(name)
            NetworkHeartbeat.objects.filter(pk=name).update(heartbeat_at=timezone.now() - TTL)
            self.assertEqual(item(self.client.get(ROOT).json(), name, "workers")["state"], "stale")
            self.assertFalse(broadcast_ready())
            pulse(name)
            self.assertTrue(self.client.get(ROOT).json()["broadcast_ready"])
            child.poll.return_value = 2
            pool.reconcile({name})
            self.assertFalse(broadcast_ready())
            self.assertEqual(item(self.client.get(ROOT).json(), name, "workers")["state"], "error")
            pool.retry_at[name] = 0
            pool.reconcile({name})
            pool.reconcile({name})
            self.assertEqual(spawn.call_count, 2)
            self.assertFalse(broadcast_ready())

    def test_failed_start_marker_prevents_launch_and_revokes_previous_readiness(self):
        self.write("telegram", True, confirm_pending=0)
        name = "process_private_messages"
        pulse(name)
        pool = supervisor.WorkerPool(Mock(), local_launcher=False, verbosity=1)
        with (
            patch.object(NetworkHeartbeat.objects, "update_or_create", side_effect=DatabaseError),
            patch.object(pool, "_spawn") as spawn,
        ):
            pool.reconcile({name})
            spawn.assert_not_called()
        self.assertIn(name, pool.retry_at)
        self.assertFalse(broadcast_ready())

    def test_personal_bark_status_independent_of_secretary_module(self):
        ModuleSwitch.objects.create(key="private_notices", enabled=False)
        self.write("bark", True)
        pulse("deliver_bark_notifications")
        response = self.client.get("/api/bark/runtime-status/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "network_enabled": True, "account_network_enabled": False,
            "worker_running": True, "listener_running": False,
        })
        self.assertEqual(self.client.get("/api/private-notices/overview/").status_code, 403)
        self.write("bark", False, 1)
        self.assertFalse(self.client.get("/api/bark/runtime-status/").json()["worker_running"])

    def test_optional_freeze_workers_wait_for_configuration_without_degrading_tron(self):
        self.write("tron", True)
        response = self.client.get(ROOT)
        self.assertEqual(response.status_code, 200)
        pending = item(response.json(), "freeze_pending", "workers")
        sources = item(response.json(), "monitor_freeze_sources", "workers")
        self.assertEqual(pending["state"], "waiting")
        self.assertIn("交易池", pending["detail"])
        self.assertEqual(sources["state"], "waiting")
        self.assertIn("个人账号网络", sources["detail"])
        self.assertEqual(item(response.json(), "tron")["state"], "waiting")


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
class NetworkConcurrencyTests(TransactionTestCase):
    def test_competing_first_writers_never_lose_a_committed_version(self):
        clients = [APIClient(), APIClient()]
        for i, client in enumerate(clients):
            client.force_login(get_user_model().objects.create_superuser(f"operator-{i}"))
        barrier = Barrier(2, timeout=15)

        def write(client):
            try:
                barrier.wait()
                return client.patch(ROOT + "bark/", {"enabled": True, "version": 0}, format="json").status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = sorted(pool.map(write, clients))
        self.assertIn(statuses, ([200, 409], [200, 503]))
        self.assertEqual(NetworkSwitch.objects.get(pk="bark").version, 1)
        self.assertEqual(LogEntry.objects.count(), 1)
