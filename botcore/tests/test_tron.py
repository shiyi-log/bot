import json
import os
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO, StringIO
from queue import Queue
from unittest.mock import Mock, call, patch

from django.contrib import admin
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APITestCase

from botcore.admin import TronAddressAdmin
from botcore.api.tron.serializers import TronAddressSerializer
from botcore.models import BotSettings, TronAddress, TronAlert, TronBlockCursor, TronTransferEvent
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address, is_valid_tron_address
from botcore.tron.monitoring import TronAddressChanged, apply_snapshot, check_address, poll_enabled_addresses
from botcore.tron.normalization import normalize_tron_resource_state
from botcore.tron.providers import (
    TronConfigurationError,
    TronGridProvider,
    TronRateLimited,
    TronSnapshot,
    configure_tron_provider,
    parse_tron_api_keys,
)
from botcore.tron.redis_store import TronRedisUnavailable
from botcore.tron.scan_cursor import load_scan_cursor
from botcore.tron.scanner import parse_block_alerts, parse_block_transfers, scan_blocks
from botcore.tron.subscriptions import update_managed_address

VALID_ADDRESS = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"


class FakeProvider:
    def get_snapshot(self, address):
        return TronSnapshot(balance_sun=1_500_000, usdt_balance_sun=2_500_000, latest_transaction_id="tx-123")


class FailingProvider:
    def get_snapshot(self, address):
        raise RuntimeError("sensitive-provider-payload")


class TronMonitorTests(TestCase):
    def setUp(self):
        self.store = MemoryTronStore()
        store_patch = patch("botcore.tron.monitoring.get_tron_store", return_value=self.store)
        store_patch.start()
        self.addCleanup(store_patch.stop)

    def test_address_validation(self):
        self.assertTrue(is_valid_tron_address(VALID_ADDRESS))
        self.assertFalse(is_valid_tron_address("T" + "x" * 33))

    def test_poll_updates_balance_and_latest_transaction_without_network(self):
        monitored = TronAddress.objects.create(address=VALID_ADDRESS)
        result = poll_enabled_addresses(FakeProvider())
        monitored.refresh_from_db()
        self.assertEqual(result, {"checked": 1, "updated": 1, "errors": 0})
        self.assertEqual(monitored.balance_sun, 1_500_000)
        self.assertEqual(monitored.usdt_balance_sun, 2_500_000)
        self.assertEqual(monitored.last_transaction_id, "tx-123")
        self.assertEqual(monitored.status, TronAddress.Status.OK)

    def test_provider_error_is_recorded_per_address(self):
        monitored = TronAddress.objects.create(address=VALID_ADDRESS)
        result = poll_enabled_addresses(FailingProvider())
        monitored.refresh_from_db()
        self.assertEqual(result["errors"], 1)
        self.assertEqual(monitored.status, TronAddress.Status.ERROR)
        self.assertEqual(monitored.last_error, "TRON provider error (RuntimeError).")

    @override_settings(TRON_REDIS_URL="redis://example.test/0")
    def test_poll_skips_provider_requests_when_configured_tron_store_is_unavailable(self):
        monitored = TronAddress.objects.create(address=VALID_ADDRESS)
        provider = FakeProvider()
        with (
            patch.object(provider, "get_snapshot") as fetch,
            patch("botcore.tron.monitoring.get_tron_store", side_effect=TronRedisUnavailable),
        ):
            with self.assertRaises(TronRedisUnavailable):
                poll_enabled_addresses(provider)

        fetch.assert_not_called()
        monitored.refresh_from_db()
        self.assertIsNone(monitored.last_checked_at)

    def test_resource_baseline_is_silent_then_change_creates_alert(self):
        monitored = TronAddress.objects.create(address=VALID_ADDRESS)
        initial = {
            "energy_limit": 100,
            "energy_used": 10,
            "energy_available": 90,
        }
        changed = {
            "energy_limit": 100,
            "energy_used": 25,
            "energy_available": 75,
        }
        baseline_permissions = {
            "owner_permission": {"threshold": 1, "keys": []},
            "witness_permission": {},
            "active_permissions": [],
        }
        apply_snapshot(monitored, TronSnapshot(
            balance_sun=1,
            resource_state=initial,
            permission_state=baseline_permissions,
        ))
        monitored.refresh_from_db()
        self.assertFalse(TronAlert.objects.exists())
        self.assertEqual(self.store.records("alerts"), [])
        self.assertEqual(monitored.permission_snapshot, baseline_permissions)

        apply_snapshot(monitored, TronSnapshot(balance_sun=1, resource_state=changed))

        alert, = self.store.records("alerts")
        self.assertEqual(alert["alert_type"], TronAlert.Type.RESOURCE_CHANGED)
        self.assertEqual(alert["previous_value"], initial)
        self.assertEqual(alert["current_value"], changed)
        self.assertFalse(TronAlert.objects.exists())

    def test_identical_resource_updates_from_stale_instances_create_one_alert(self):
        monitored = TronAddress.objects.create(address=VALID_ADDRESS, resource_snapshot={"energy_used": 10})
        stale = TronAddress.objects.get(pk=monitored.pk)
        snapshot = TronSnapshot(balance_sun=1, resource_state={"energy_used": 25})

        apply_snapshot(monitored, snapshot)
        apply_snapshot(stale, snapshot)

        self.assertEqual(len(self.store.records("alerts")), 1)
        self.assertFalse(TronAlert.objects.exists())

    def test_resource_baseline_resets_when_an_address_is_reselected(self):
        monitored = TronAddress.objects.create(address=VALID_ADDRESS)
        initial = TronSnapshot(balance_sun=1, resource_state={"energy_available": 10})
        reselected = TronSnapshot(balance_sun=2, resource_state={"energy_available": 20})
        apply_snapshot(monitored, initial)

        second_address = hex_to_address("41" + "00" * 19 + "01")
        update_managed_address(monitored, {"address": second_address})
        current = update_managed_address(monitored, {"address": VALID_ADDRESS})

        with self.assertRaises(TronAddressChanged):
            apply_snapshot(monitored, initial)
        apply_snapshot(current, reselected)

        baseline = self.store.get("resource_baselines", monitored.pk)
        self.assertEqual(baseline["generation"], 2)
        self.assertEqual(baseline["value"], reselected.resource_state)
        self.assertEqual(self.store.records("alerts"), [])

    def test_admin_retarget_resets_monitoring_generation_and_snapshot(self):
        monitored = TronAddress.objects.create(
            address=VALID_ADDRESS, balance_sun=55, resource_snapshot={"energy_available": 10},
        )
        monitored.address = hex_to_address("41" + "00" * 19 + "01")
        monitored.label = "新地址"
        editor = TronAddressAdmin(TronAddress, admin.site)

        editor.save_model(None, monitored, Mock(changed_data=["address", "label"]), change=True)

        self.assertEqual(monitored.monitoring_generation, 1)
        self.assertEqual(monitored.label, "新地址")
        self.assertEqual(monitored.balance_sun, 0)
        self.assertEqual(monitored.resource_snapshot, {})

    def test_polling_snapshot_preserves_permissions_written_after_it_was_loaded(self):
        stale = TronAddress.objects.create(address=VALID_ADDRESS)
        scanner_permissions = {"owner_permission": {"threshold": 2}}
        TronAddress.objects.filter(pk=stale.pk).update(permission_snapshot=scanner_permissions)

        apply_snapshot(stale, TronSnapshot(balance_sun=1, permission_state={"owner_permission": {"threshold": 1}}))

        stale.refresh_from_db()
        self.assertEqual(stale.permission_snapshot, scanner_permissions)

    def test_retry_after_sql_snapshot_rollback_preserves_one_redis_alert(self):
        monitored = TronAddress.objects.create(address=VALID_ADDRESS, resource_snapshot={"energy_used": 10})
        snapshot = TronSnapshot(balance_sun=1, resource_state={"energy_used": 25})

        with patch.object(TronAddress, "save", side_effect=RuntimeError("write failed")):
            with self.assertRaisesRegex(RuntimeError, "write failed"):
                apply_snapshot(monitored, snapshot)

        monitored.refresh_from_db()
        self.assertEqual(monitored.resource_snapshot, {"energy_used": 10})
        self.assertEqual(monitored.balance_sun, 0)
        self.assertEqual(len(self.store.records("alerts")), 1)

        apply_snapshot(monitored, snapshot)
        monitored.refresh_from_db()
        self.assertEqual(monitored.resource_snapshot, snapshot.resource_state)
        self.assertEqual(len(self.store.records("alerts")), 1)
        self.assertFalse(TronAlert.objects.exists())

    def test_check_keeps_newer_snapshot_when_earlier_provider_call_finishes_last(self):
        monitored = TronAddress.objects.create(address=VALID_ADDRESS, resource_snapshot={"energy_used": 10})
        earlier = timezone.now()
        later = earlier + timedelta(seconds=1)
        newer_snapshot = TronSnapshot(balance_sun=2, resource_state={"energy_used": 25})

        class LateProvider:
            def get_snapshot(self, address):
                apply_snapshot(monitored, newer_snapshot, checked_at=later)
                return TronSnapshot(balance_sun=1, resource_state={"energy_used": 20})

        with patch("botcore.tron.monitoring.timezone.now", return_value=earlier):
            current = check_address(monitored, LateProvider())

        self.assertEqual(current.last_checked_at, later)
        self.assertEqual(current.balance_sun, 2)
        alert, = self.store.records("alerts")
        self.assertEqual(alert["current_value"], {"energy_used": 25})

    def test_check_does_not_apply_result_to_an_edited_address(self):
        monitored = TronAddress.objects.create(address=VALID_ADDRESS)

        class ChangedAddressProvider:
            def get_snapshot(self, address):
                TronAddress.objects.filter(pk=monitored.pk).update(address="changed")
                return TronSnapshot(balance_sun=1, resource_state={"energy_used": 20})

        with self.assertRaises(TronAddressChanged):
            check_address(monitored, ChangedAddressProvider())

        monitored.refresh_from_db()
        self.assertEqual(monitored.address, "changed")
        self.assertEqual(monitored.balance_sun, 0)
        self.assertFalse(TronAlert.objects.exists())

    def test_configuration_edit_preserves_monitor_fields_from_a_newer_snapshot(self):
        stale = TronAddress.objects.create(address=VALID_ADDRESS)
        apply_snapshot(stale, TronSnapshot(balance_sun=8, resource_state={"energy_used": 10}))

        serializer = TronAddressSerializer(stale, data={"label": "New label"}, partial=True)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()

        stale.refresh_from_db()
        self.assertEqual(stale.label, "New label")
        self.assertEqual(stale.balance_sun, 8)
        self.assertEqual(stale.resource_snapshot, {"energy_used": 10})


class TronConfigurationTests(APITestCase):
    def setUp(self):
        self.enterContext(patch("botcore.tron.monitoring.get_tron_store", return_value=MemoryTronStore()))

    def test_configuration_prefers_database_keys_and_uses_environment_fallback(self):
        settings = BotSettings.load()
        settings.tron_api_url = "https://example.test/tron/"
        settings.tron_api_key_env_var = "CUSTOM_TRON_KEY"
        settings.tron_api_key = "database1,database2"
        settings.save()
        with patch.dict(os.environ, {
            "ENABLE_TRON_NETWORK": "1", "CUSTOM_TRON_KEY": "environment1；environment2,environment1",
            "TRON_USDT_CONTRACT": VALID_ADDRESS,
        }):
            provider, _ = configure_tron_provider()
            self.assertEqual(provider.api_url, "https://example.test/tron")
            self.assertEqual(provider.usdt_contract, VALID_ADDRESS)
            self.assertEqual(provider.api_keys, ["database1", "database2"])
            settings.tron_api_key = " "
            settings.save(update_fields=["tron_api_key"])
            provider, _ = configure_tron_provider()
            self.assertEqual(provider.api_keys, ["environment1", "environment2"])

    def test_default_environment_key_setting_accepts_multiple_keys(self):
        with patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "1", "TRONGRID_API_KEY": "first\nsecond"}):
            provider, _ = configure_tron_provider()

        self.assertEqual(provider.api_keys, ["first", "second"])

    @override_settings(DEBUG=True, CONFIG_ENCRYPTION_KEY="")
    def test_debug_tron_provider_accepts_configured_key_without_telegram_encryption_key(self):
        BotSettings.objects.create(tron_api_key="offline-tron-key-fixture")

        with (
            patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "1"}, clear=True),
            patch("urllib.request.urlopen") as urlopen,
        ):
            provider, _ = configure_tron_provider()

        self.assertEqual(provider.api_keys, ["offline-tron-key-fixture"])
        urlopen.assert_not_called()

    def test_monitor_requires_monitoring_enabled_but_scanner_and_manual_check_do_not(self):
        settings = BotSettings.load()
        settings.tron_api_key = "configured"
        settings.save(update_fields=["tron_api_key"])
        address = TronAddress.objects.create(address=VALID_ADDRESS, enabled=False)

        with patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "1"}):
            with self.assertRaisesRegex(TronConfigurationError, "monitoring is disabled"):
                configure_tron_provider(require_monitoring=True)
            with self.assertRaisesRegex(CommandError, "monitoring is disabled"):
                call_command("monitor_tron", "--once", stdout=StringIO())
            with (
                patch.object(TronGridProvider, "get_scan_tip", return_value=(0, None)),
                patch.object(TronGridProvider, "get_block", return_value={}),
                patch("botcore.management.commands.scan_tron_blocks.get_tron_store", return_value=MemoryTronStore()),
            ):
                call_command("scan_tron_blocks", "--once", stdout=StringIO())
            with patch.object(TronGridProvider, "get_snapshot", FakeProvider.get_snapshot):
                response = self.client.post(f"/api/tron/addresses/{address.pk}/check/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["balance_sun"], 1_500_000)

    def test_manual_check_reports_provider_failure_with_sanitized_persisted_error(self):
        settings = BotSettings.load()
        settings.tron_api_key = "configured"
        settings.save(update_fields=["tron_api_key"])
        address = TronAddress.objects.create(address=VALID_ADDRESS)
        with (
            patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "1"}),
            patch.object(TronGridProvider, "get_snapshot", FailingProvider.get_snapshot),
        ):
            response = self.client.post(f"/api/tron/addresses/{address.pk}/check/")

        self.assertEqual(response.status_code, 502)
        address.refresh_from_db()
        self.assertEqual(address.status, TronAddress.Status.ERROR)
        self.assertEqual(address.last_error, "TRON provider error (RuntimeError).")

    def test_manual_check_reports_conflict_when_address_changed_during_provider_call(self):
        settings = BotSettings.load()
        settings.tron_api_key = "configured"
        settings.save(update_fields=["tron_api_key"])
        address = TronAddress.objects.create(address=VALID_ADDRESS)

        def fetch_after_address_change(value):
            self.assertEqual(value, VALID_ADDRESS)
            TronAddress.objects.filter(pk=address.pk).update(address="changed")
            return TronSnapshot(balance_sun=5)

        with (
            patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "1"}),
            patch.object(TronGridProvider, "get_snapshot", side_effect=fetch_after_address_change),
        ):
            response = self.client.post(f"/api/tron/addresses/{address.pk}/check/")

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["detail"], "TRON address changed during the check.")
        address.refresh_from_db()
        self.assertEqual(address.balance_sun, 0)


@patch("botcore.tron.providers.network_enabled_strict", new=lambda key: key == "tron")
class TronProviderTests(SimpleTestCase):
    def test_parse_api_keys_accepts_common_separators_and_deduplicates(self):
        self.assertEqual(
            parse_tron_api_keys(" alpha\nbeta,alpha； gamma; beta，delta\talpha "),
            ["alpha", "beta", "gamma", "delta"],
        )

    def test_parse_api_keys_handles_single_key_and_blank_input(self):
        self.assertEqual(parse_tron_api_keys("  alpha  "), ["alpha"])
        for raw in (None, "", " \n\t ", " ,;，； "):
            with self.subTest(raw=raw):
                self.assertEqual(parse_tron_api_keys(raw), [])

    def test_get_and_post_rotate_keys_and_retry_after_401(self):
        provider = TronGridProvider("https://api.trongrid.io", "first\nsecond\nthird")

        opened = []

        def fake_urlopen(request, timeout):
            opened.append((request.get_method(), request.get_header("Tron-pro-api-key")))
            if len(opened) == 1:
                raise urllib.error.HTTPError(request.full_url, 401, "unauthorized", {}, None)
            return BytesIO(b'{"ok": true}')

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            self.assertEqual(provider._get("/v1/accounts/T"), {"ok": True})
            self.assertEqual(provider._post("/wallet/getnowblock", {}), {"ok": True})
            self.assertEqual(provider._get("/v1/accounts/T"), {"ok": True})

        self.assertEqual(opened, [("GET", "first"), ("GET", "second"), ("POST", "third"), ("GET", "second")])

    @patch("botcore.tron.providers.monotonic", return_value=100)
    def test_all_rejected_keys_fail_cleanly_and_can_recover(self, clock):
        provider = TronGridProvider("https://example.test", "synthetic-first,synthetic-second")
        rejection = urllib.error.HTTPError(
            "https://example.test/synthetic-private-url", 401, "synthetic private response", None, None,
        )
        with patch("urllib.request.urlopen", side_effect=[rejection, rejection, BytesIO(b"{}")]) as opened:
            for _ in range(2):
                with self.assertRaises(urllib.error.HTTPError) as rejected:
                    provider._get("/status")
                self.assertEqual(rejected.exception.code, 401)
                self.assertEqual(rejected.exception.url, "")
                self.assertNotIn("synthetic", str(rejected.exception))
            self.assertEqual(opened.call_count, 2)
            clock.return_value += 60
            self.assertEqual(provider._get("/status"), {})

        self.assertEqual([call.args[0].get_header("Tron-pro-api-key") for call in opened.call_args_list], [
            "synthetic-first", "synthetic-second", "synthetic-first",
        ])

    @patch("botcore.tron.providers.monotonic", return_value=100)
    def test_429_pauses_all_keys_and_keeps_rotation_after_retry_after(self, clock):
        provider = TronGridProvider("https://example.test", "first,second")
        throttled = urllib.error.HTTPError(
            "https://example.test/synthetic-private-path", 429, "synthetic private response",
            {"Retry-After": "40"}, None,
        )
        with patch("urllib.request.urlopen", side_effect=[throttled, BytesIO(b"{}")]) as opened:
            with self.assertRaises(TronRateLimited) as limited:
                provider._get("/status")
            self.assertEqual(limited.exception.code, 429)
            self.assertEqual(limited.exception.retry_after, 40)
            self.assertEqual(limited.exception.url, "")
            self.assertNotIn("synthetic", str(limited.exception))
            opened.assert_called_once()

            clock.return_value += 39.5
            with self.assertRaises(TronRateLimited) as waiting:
                provider._post("/wallet/getnowblock", {})
            self.assertEqual(waiting.exception.retry_after, 1)
            opened.assert_called_once()

            clock.return_value += 0.5
            self.assertEqual(provider._post("/wallet/getnowblock", {}), {})

        self.assertEqual([call.args[0].get_header("Tron-pro-api-key") for call in opened.call_args_list], [
            "first", "second",
        ])

    @patch("botcore.tron.providers.time", return_value=1_000)
    @patch("botcore.tron.providers.monotonic", return_value=100)
    def test_403_respects_retry_after_http_date_when_present(self, _monotonic, _clock):
        provider = TronGridProvider("https://example.test", "first,second")
        blocked = urllib.error.HTTPError(
            "https://example.test", 403, "blocked", {"Retry-After": "Thu, 01 Jan 1970 00:17:35 GMT"}, None,
        )
        with patch("urllib.request.urlopen", side_effect=blocked) as opened:
            with self.assertRaises(TronRateLimited) as limited:
                provider._get("/status")

        self.assertEqual(limited.exception.code, 403)
        self.assertEqual(limited.exception.retry_after, 55)
        opened.assert_called_once()

    @patch("botcore.tron.providers.monotonic", return_value=100)
    @patch("botcore.tron.providers.randint", return_value=20)
    def test_429_with_oversized_numeric_retry_after_recovers_after_fallback(self, jitter, clock):
        provider = TronGridProvider("https://example.test", "first,second")
        throttled = urllib.error.HTTPError(
            "https://example.test", 429, "limited", {"Retry-After": "9" * 400}, None,
        )
        with patch("urllib.request.urlopen", side_effect=[throttled, BytesIO(b"{}")]):
            with self.assertRaises(TronRateLimited) as limited:
                provider._get("/status")
            self.assertEqual(limited.exception.retry_after, 20)
            clock.return_value += 20
            self.assertEqual(provider._get("/status"), {})

        jitter.assert_called_once_with(15, 30)

    @patch("botcore.tron.providers.monotonic", return_value=100)
    @patch("botcore.tron.providers.randint", side_effect=lambda low, high: high)
    def test_429_without_retry_after_backs_off_with_jitter_until_success(self, jitter, clock):
        provider = TronGridProvider("https://example.test", "first,second")
        throttled = urllib.error.HTTPError("https://example.test", 429, "limited", None, None)
        with patch("urllib.request.urlopen", side_effect=[throttled, throttled, BytesIO(b"{}"), throttled]):
            for delay in (30, 60):
                with self.assertRaises(TronRateLimited) as limited:
                    provider._get("/status")
                self.assertEqual(limited.exception.retry_after, delay)
                clock.return_value += delay
            self.assertEqual(provider._get("/status"), {})
            with self.assertRaises(TronRateLimited) as limited:
                provider._get("/status")
            self.assertEqual(limited.exception.retry_after, 30)

        self.assertEqual([call.args for call in jitter.call_args_list], [(15, 30), (30, 60), (15, 30)])

    @patch("botcore.tron.providers.monotonic", return_value=100)
    @patch("botcore.tron.providers.randint", side_effect=lambda low, high: high)
    def test_concurrent_block_requests_share_cooldown_and_resume_after_throttled_key(self, jitter, clock):
        provider = TronGridProvider("https://example.test", "first,second,third")
        opened = Queue()
        release = {number: threading.Event() for number in range(11, 16)}
        throttled = {11: {}, 13: {}, 14: {"Retry-After": "45"}, 15: {"Retry-After": "5"}, 16: {}}

        def fake_urlopen(request, timeout):
            number = json.loads(request.data)["num"]
            opened.put((number, request.get_header("Tron-pro-api-key")))
            if number in release and not release[number].wait(5):
                raise AssertionError("等待测试释放请求超时。")
            if number in throttled:
                raise urllib.error.HTTPError(request.full_url, 429, "limited", throttled[number], None)
            return BytesIO(json.dumps({"block_header": {"raw_data": {"number": number}}}).encode())

        with (
            patch("urllib.request.urlopen", side_effect=fake_urlopen) as transport,
            ThreadPoolExecutor(max_workers=len(release)) as executor,
        ):
            try:
                pending = {}
                for number, key in zip(release, ("first", "second", "third", "first", "second")):
                    pending[number] = executor.submit(provider.get_block, number)
                    self.assertEqual(opened.get(timeout=5), (number, key))

                for number, retry_after in ((11, 30), (13, 30), (14, 45), (15, 45)):
                    release[number].set()
                    with self.assertRaises(TronRateLimited) as limited:
                        pending[number].result(timeout=5)
                    self.assertEqual(limited.exception.retry_after, retry_after)

                self.assertEqual(provider.active_rate_limit().retry_after, 45)
                with self.assertRaises(TronRateLimited):
                    provider.get_block(16)
                self.assertEqual(transport.call_count, 5)

                clock.return_value += 45
                self.assertIsNone(provider.active_rate_limit())
                release[12].set()
                self.assertEqual(pending[12].result(timeout=5)["block_header"]["raw_data"]["number"], 12)
                with self.assertRaises(TronRateLimited) as resumed:
                    provider.get_block(16)
                self.assertEqual(opened.get(timeout=5), (16, "second"))
                self.assertEqual(resumed.exception.retry_after, 60)
            finally:
                for ready in release.values():
                    ready.set()

        self.assertEqual([call.args for call in jitter.call_args_list], [(15, 30), (30, 60)])

    @patch("botcore.tron.providers.monotonic", return_value=100)
    @patch("botcore.tron.providers.randint", return_value=30)
    def test_late_throttle_starts_cooldown_after_the_previous_one_expires(self, jitter, clock):
        provider = TronGridProvider("https://example.test", "first,second")
        pending = threading.Event()
        release = threading.Event()

        def fake_urlopen(request, timeout):
            number = json.loads(request.data)["num"]
            if number == 21:
                pending.set()
                if not release.wait(5):
                    raise AssertionError("等待测试释放请求超时。")
                raise urllib.error.HTTPError(request.full_url, 429, "limited", None, None)
            if number == 22:
                raise urllib.error.HTTPError(request.full_url, 429, "limited", {"Retry-After": "1"}, None)
            return BytesIO(b'{"block_header":{"raw_data":{"number":23}}}')

        with (
            patch("urllib.request.urlopen", side_effect=fake_urlopen) as transport,
            ThreadPoolExecutor(max_workers=1) as executor,
        ):
            try:
                earlier = executor.submit(provider.get_block, 21)
                self.assertTrue(pending.wait(5))
                with self.assertRaises(TronRateLimited) as first:
                    provider.get_block(22)
                self.assertEqual(first.exception.retry_after, 1)

                clock.return_value += 1
                release.set()
                with self.assertRaises(TronRateLimited) as late:
                    earlier.result(timeout=5)
                self.assertEqual(late.exception.retry_after, 30)
                with self.assertRaises(TronRateLimited):
                    provider.get_block(23)
                self.assertEqual(transport.call_count, 2)

                clock.return_value += 30
                provider.get_block(23)
                self.assertEqual(transport.call_args.args[0].get_header("Tron-pro-api-key"), "second")
            finally:
                release.set()

        jitter.assert_called_once_with(15, 30)

    # 该时刻加 36 秒再相减会得到 36.000000000000014，直接向上取整会多等一秒。
    @patch("botcore.tron.providers.monotonic", return_value=100.002)
    def test_structured_rate_limit_response_pauses_all_keys(self, clock):
        provider = TronGridProvider("https://example.test", "first,second")
        response = BytesIO(b'{"success":false,"statusCode":429,"error":"synthetic"}')
        response.headers = {"Retry-After": "36"}
        with patch("urllib.request.urlopen", return_value=response) as opened:
            with self.assertRaises(TronRateLimited) as limited:
                provider.get_block(7)
            self.assertEqual(limited.exception.retry_after, 36)
            with self.assertRaises(TronRateLimited) as waiting:
                provider.get_block(8)
            self.assertEqual(waiting.exception.retry_after, 36)
            clock.return_value += 0.5
            self.assertEqual(provider.active_rate_limit().retry_after, 36)
            clock.return_value += 35.5
            self.assertIsNone(provider.active_rate_limit())
        opened.assert_called_once()

    def test_api_key_is_sent_on_initial_request_and_omitted_on_redirects(self):
        provider = TronGridProvider("https://tron-origin.example.test", "synthetic-redirect-test-key")
        handler = urllib.request.HTTPRedirectHandler()
        for method, fetch in (
            ("GET", lambda: provider._get("/v1/accounts/T")),
            ("POST", lambda: provider._post("/wallet/getnowblock", {})),
        ):
            with self.subTest(method=method), patch("urllib.request.urlopen", return_value=BytesIO(b"{}")) as open_url:
                self.assertEqual(fetch(), {})
                request = open_url.call_args.args[0]
                self.assertEqual(request.get_method(), method)
                self.assertEqual(request.get_header("Tron-pro-api-key"), "synthetic-redirect-test-key")

                for target in (
                    "https://redirected.example.test/read",
                    "http://tron-origin.example.test/read",
                    "https://tron-origin.example.test/read",
                ):
                    with self.subTest(target=target):
                        redirected = handler.redirect_request(request, None, 302, "Found", {}, target)
                        self.assertIsNotNone(redirected)
                        self.assertFalse(redirected.has_header("Tron-pro-api-key"))

    def test_snapshot_extracts_usdt_from_trc20(self):
        provider = TronGridProvider("https://api.trongrid.io", "key")
        account = {"data": [{
            "balance": 123,
            "trc20": [{provider.usdt_contract: "456"}],
            "owner_permission": {
                "type": 0,
                "id": 0,
                "permission_name": "owner",
                "threshold": 1,
                "keys": [{"address": "41" + "00" * 20, "weight": 1}],
            },
            "active_permission": [],
        }]}
        transactions = {"data": [{"txID": "tx-1"}]}
        resources = {"EnergyLimit": 100, "EnergyUsed": 40, "freeNetLimit": 600, "freeNetUsed": 20}
        with patch.object(provider, "_get", side_effect=[account, transactions]), patch.object(
            provider, "_post", return_value=resources
        ) as post:
            snapshot = provider.get_snapshot("T")
        self.assertEqual(snapshot.usdt_balance_sun, 456)
        self.assertEqual(snapshot.resource_state["energy_available"], 60)
        self.assertEqual(snapshot.resource_state["bandwidth_available"], 580)
        self.assertEqual(snapshot.permission_state["owner_permission"]["threshold"], 1)
        post.assert_called_once_with("/wallet/getaccountresource", {"address": "T", "visible": True})

    def test_resource_normalization_is_stable_and_account_scoped(self):
        normalized = normalize_tron_resource_state({
            "EnergyLimit": "10",
            "EnergyUsed": 3,
            "NetLimit": 5,
            "NetUsed": 2,
            "freeNetLimit": 7,
            "freeNetUsed": 1,
            "TotalEnergyLimit": 999,
            "assetNetUsed": {"2": "4", "1": 3},
        })
        self.assertEqual(normalized["energy_available"], 7)
        self.assertEqual(normalized["bandwidth_available"], 9)
        self.assertEqual(normalized["asset_net_used"], {"1": 3, "2": 4})
        self.assertNotIn("TotalEnergyLimit", normalized)

    def test_parse_block_transfers_handles_trx_and_usdt(self):
        owner = "41" + "00" * 20
        recipient = "41" + "00" * 19 + "01"
        contract = "41ea51342dabbb928ae1e576bd39eff8aaf070a8c6"
        block = {
            "block_header": {"raw_data": {"timestamp": 1700000000000}},
            "transactions": [
                {"txID": "trx-tx", "ret": [{"contractRet": "SUCCESS"}], "raw_data": {"contract": [{"type": "TransferContract", "parameter": {"value": {"owner_address": owner, "to_address": recipient, "amount": 9}}}]}},
                {"txID": "usdt-tx", "ret": [{"contractRet": "SUCCESS"}], "raw_data": {"contract": [{"type": "TriggerSmartContract", "parameter": {"value": {"owner_address": owner, "contract_address": contract, "data": "a9059cbb" + ("00" * 12) + recipient[2:] + ("00" * 31) + "07"}}}]}},
            ],
        }
        events = parse_block_transfers(block, 123, usdt_contract=hex_to_address(contract))
        self.assertEqual([event["currency"] for event in events], ["TRX", "USDT"])
        self.assertEqual(events[1]["amount_sun"], 7)

    def test_parse_block_alerts_handles_approval_and_permission_update(self):
        owner = "41" + "00" * 20
        spender = "41" + "00" * 19 + "01"
        contract = "41" + "00" * 19 + "02"
        block = {
            "block_header": {"raw_data": {"timestamp": 1700000000000}},
            "transactions": [
                {
                    "txID": "approve-tx",
                    "ret": [{"contractRet": "SUCCESS"}],
                    "raw_data": {"contract": [{
                        "type": "TriggerSmartContract",
                        "parameter": {"value": {
                            "owner_address": owner,
                            "contract_address": contract,
                            "data": "095ea7b3" + ("00" * 12) + spender[2:] + ("00" * 31) + "09",
                        }},
                    }]},
                },
                {
                    "txID": "permission-tx",
                    "ret": [{"contractRet": "SUCCESS"}],
                    "raw_data": {"contract": [{
                        "type": "AccountPermissionUpdateContract",
                        "parameter": {"value": {
                            "owner_address": owner,
                            "owner": {
                                "type": 0,
                                "id": 0,
                                "permission_name": "owner",
                                "threshold": 2,
                                "keys": [{"address": spender, "weight": 1}],
                            },
                            "actives": [],
                        }},
                    }]},
                },
                {
                    "txID": "failed-approve",
                    "ret": [{"contractRet": "REVERT"}],
                    "raw_data": {"contract": [{
                        "type": "TriggerSmartContract",
                        "parameter": {"value": {
                            "owner_address": owner,
                            "contract_address": contract,
                            "data": "095ea7b3" + ("00" * 12) + spender[2:] + ("00" * 31) + "01",
                        }},
                    }]},
                },
            ],
        }

        alerts = parse_block_alerts(block, 123)

        self.assertEqual([alert["alert_type"] for alert in alerts], [
            TronAlert.Type.AUTHORIZATION_CHANGED,
            TronAlert.Type.PERMISSION_CHANGED,
        ])
        self.assertEqual(alerts[0]["current_value"]["amount_raw"], "9")
        self.assertEqual(alerts[1]["current_value"]["owner_permission"]["threshold"], 2)
        self.assertEqual(alerts[1]["current_value"]["owner_permission"]["type"], "Owner")

    def test_block_parsers_require_explicit_success_result(self):
        owner = "41" + "00" * 20
        recipient = "41" + "00" * 19 + "01"
        contract = "41" + "00" * 19 + "02"
        block = {"transactions": [{
            "txID": "unknown-result",
            "raw_data": {"contract": [
                {"type": "TransferContract", "parameter": {"value": {
                    "owner_address": owner,
                    "to_address": recipient,
                    "amount": 1,
                }}},
                {"type": "TriggerSmartContract", "parameter": {"value": {
                    "owner_address": owner,
                    "contract_address": contract,
                    "data": "095ea7b3" + ("00" * 12) + recipient[2:] + ("00" * 31) + "01",
                }}},
            ]},
        }]}

        self.assertEqual(parse_block_transfers(block, 1), [])
        self.assertEqual(parse_block_alerts(block, 1), [])


class TronBlockScannerTests(TransactionTestCase):
    def setUp(self):
        self.store = MemoryTronStore()
        self.enterContext(patch("botcore.tron.scanner.get_tron_store", side_effect=lambda: self.store))

    def seed_cursor(self, next_block: int, last_scanned_block: int = 0) -> None:
        self.store.atomic(lambda txn: txn.put("cursor", "mainnet", {
            "next_block": next_block, "last_scanned_block": last_scanned_block,
        }))

    def cursor(self) -> dict:
        return self.store.get("cursor", "mainnet")

    def test_default_scan_starts_at_sampled_latest_height(self):
        provider = Mock()
        provider.get_latest_block_number.return_value = 132
        provider.get_block.return_value = {"transactions": []}

        result = scan_blocks(provider)

        provider.get_block.assert_called_once_with(132)
        self.assertEqual(result["scanned"], 1)
        self.assertEqual(self.cursor()["last_scanned_block"], 132)
        self.assertEqual(self.cursor()["next_block"], 133)

    def test_skip_requires_more_than_fifty_eligible_blocks(self):
        for latest, confirmations, expected_height, skipped in (
            (150, 0, 101, 0), (151, 0, 151, 50), (151, 1, 101, 0), (152, 1, 151, 50),
        ):
            with self.subTest(latest=latest, confirmations=confirmations):
                self.store = MemoryTronStore()
                self.seed_cursor(101, 100)
                provider = Mock()
                provider.get_latest_block_number.return_value = latest
                provider.get_block.return_value = {}

                result = scan_blocks(provider, confirmations=confirmations, single_block=True)

                provider.get_block.assert_called_once_with(expected_height)
                self.assertEqual(result["latest"], latest)
                self.assertEqual(result.get("skipped", 0), skipped)
                self.assertEqual(result["scanned"], 1)
                self.assertEqual(self.cursor()["next_block"], expected_height + 1)

    def test_skip_preserves_cursor_until_current_target_commits(self):
        self.seed_cursor(101, 100)
        initial = load_scan_cursor(self.store, 151)
        provider = Mock()
        provider.get_latest_block_number.side_effect = [151, 152, 153]
        provider.get_block.side_effect = [TimeoutError("synthetic node timeout"), {}, {}]
        progress = Mock()

        with self.assertRaises(TimeoutError):
            scan_blocks(provider, single_block=True, on_block_committed=progress)
        self.assertEqual(self.cursor(), initial)
        with patch.object(self.store, "_commit", side_effect=RuntimeError("synthetic Redis write failure")):
            with self.assertRaisesMessage(RuntimeError, "synthetic Redis write failure"):
                scan_blocks(provider, single_block=True, on_block_committed=progress)
        self.assertEqual(self.cursor(), initial)
        progress.assert_not_called()

        result = scan_blocks(provider, single_block=True, on_block_committed=progress)

        self.assertEqual(provider.get_block.call_args_list, [call(151), call(152), call(153)])
        self.assertEqual(result["skipped"], 52)
        progress.assert_called_once_with(153, 153)
        self.assertEqual(self.cursor()["next_block"], 154)

    def test_skip_does_not_overwrite_a_concurrently_advanced_cursor(self):
        self.seed_cursor(101, 100)
        provider = Mock()
        provider.get_latest_block_number.return_value = 151

        def concurrently_advance(number):
            self.seed_cursor(102, 101)
            return {}

        provider.get_block.side_effect = concurrently_advance
        result = scan_blocks(provider, single_block=True)

        provider.get_block.assert_called_once_with(151)
        self.assertEqual(result["scanned"], 0)
        self.assertNotIn("skipped", result)
        self.assertEqual(result["last_scanned_block"], 101)
        self.assertEqual(self.cursor()["next_block"], 102)

        # 竞争者提交一块后仅剩 50 块，下一轮必须从新游标继续。
        provider.get_block.side_effect = None
        provider.get_block.return_value = {}
        resumed = scan_blocks(provider, single_block=True)
        provider.get_block.assert_called_with(102)
        self.assertNotIn("skipped", resumed)
        self.assertEqual(self.cursor()["next_block"], 103)

    def test_current_height_distinguishes_uncommitted_start_from_scanned_genesis(self):
        provider = Mock()
        provider.get_latest_block_number.return_value = 1
        provider.get_block.return_value = {}

        pending = scan_blocks(provider, should_stop=lambda: True)

        provider.get_block.assert_not_called()
        self.assertEqual(self.cursor()["next_block"], 1)
        self.assertIsNone(pending["last_scanned_block"])

        provider.get_latest_block_number.return_value = 0
        self.store = MemoryTronStore()
        committed = scan_blocks(provider)

        provider.get_block.assert_called_once_with(0)
        self.assertEqual(committed["last_scanned_block"], 0)

    def test_parallel_fetch_commits_in_height_order_and_respects_block_limit(self):
        provider = Mock()
        provider.get_latest_block_number.return_value = 108
        opened = threading.Barrier(4)
        higher_ready = threading.Event()
        received = []
        committed = []

        def get_block(number):
            opened.wait(timeout=5)
            if number == 100 and not higher_ready.wait(timeout=5):
                raise AssertionError("没有先收到较高区块")
            received.append(number)
            if number == 101:
                higher_ready.set()
            return {}

        provider.get_block.side_effect = get_block
        self.seed_cursor(100, 99)
        result = scan_blocks(
            provider, fetch_workers=4, batch_size=4,
            on_block_committed=lambda height, target: committed.append(height),
        )

        self.assertCountEqual(received, [100, 101, 102, 103])
        self.assertLess(received.index(101), received.index(100))
        self.assertEqual(committed, [100, 101, 102, 103])
        self.assertEqual(result["scanned"], 4)
        self.assertEqual(self.cursor()["next_block"], 104)

    def test_parallel_fetch_failure_leaves_later_prefetched_heights_uncommitted(self):
        provider = Mock()
        provider.get_latest_block_number.return_value = 103
        committed = []

        def get_block(number):
            if number == 101:
                raise TronRateLimited(25)
            return {}

        def record_commit(height, target):
            committed.append(height)

        provider.get_block.side_effect = get_block
        self.seed_cursor(100, 99)
        with self.assertRaises(TronRateLimited):
            scan_blocks(provider, fetch_workers=4, on_block_committed=record_commit)

        self.assertEqual(committed, [100])
        self.assertEqual(self.cursor()["next_block"], 101)
        provider.get_block.side_effect = lambda number: {}
        self.assertEqual(scan_blocks(provider, fetch_workers=4, on_block_committed=record_commit)["scanned"], 3)
        self.assertEqual(committed, [100, 101, 102, 103])
        self.assertEqual(self.cursor()["next_block"], 104)

    def test_parallel_fetch_shutdown_keeps_the_next_height_for_resume(self):
        provider = Mock()
        provider.get_latest_block_number.return_value = 103
        provider.get_block.return_value = {}
        self.seed_cursor(100, 99)
        result = scan_blocks(provider, fetch_workers=4, should_stop=lambda: self.cursor()["next_block"] > 100)

        self.assertEqual(result["scanned"], 1)
        self.assertEqual(self.cursor()["next_block"], 101)

    def test_scan_drains_confirmed_range_in_order_without_a_default_limit(self):
        requested_blocks = []
        progress = []

        class FakeBlockProvider:
            def get_latest_block_number(self):
                return 132

            def get_block(self, number):
                requested_blocks.append(number)
                return {"transactions": []}

        def on_block_committed(number, target):
            self.assertEqual(self.cursor()["next_block"], number + 1)
            progress.append((number, target))

        self.seed_cursor(100, 99)
        result = scan_blocks(FakeBlockProvider(), confirmations=2, on_block_committed=on_block_committed)

        self.assertEqual(result["latest"], 132)
        self.assertEqual(result["scanned"], 31)
        self.assertEqual(requested_blocks, list(range(100, 131)))
        self.assertEqual(progress, [(number, 130) for number in range(100, 131)])
        self.assertEqual(self.cursor()["last_scanned_block"], 130)
        self.assertEqual(self.cursor()["next_block"], 131)
        self.assertFalse(TronBlockCursor.objects.exists())

    def test_retry_keeps_first_confirmed_block_when_head_advances(self):
        class FakeBlockProvider:
            latest = 105

            def __init__(self):
                self.requested_blocks = []

            def get_latest_block_number(self):
                return self.latest

            def get_block(self, number):
                self.requested_blocks.append(number)
                if len(self.requested_blocks) == 1:
                    raise TimeoutError("synthetic first block timeout")
                return {"transactions": []}

        for legacy_cursor in (False, True):
            with self.subTest(legacy_cursor=legacy_cursor):
                self.store = MemoryTronStore()
                if legacy_cursor:
                    self.seed_cursor(0)
                provider = FakeBlockProvider()

                with self.assertRaises(TimeoutError):
                    scan_blocks(provider, confirmations=2)
                self.assertEqual(self.cursor()["next_block"], 103)
                self.assertEqual(self.cursor()["last_scanned_block"], 0)
                self.assertTrue(self.store.get("meta", "initialized")["mainnet_cursor_established"])

                provider.latest = 107
                result = scan_blocks(provider, confirmations=2)

                self.assertEqual(provider.requested_blocks, [103, 103, 104, 105])
                self.assertEqual(result["scanned"], 3)
                self.assertEqual(self.cursor()["last_scanned_block"], 105)
                self.assertEqual(self.cursor()["next_block"], 106)

    def test_explicit_block_limit_keeps_the_next_block_for_a_later_scan(self):
        requested_blocks = []

        class FakeBlockProvider:
            def get_latest_block_number(self):
                return 105

            def get_block(self, number):
                requested_blocks.append(number)
                return {"transactions": []}

        self.seed_cursor(100, 99)
        result = scan_blocks(FakeBlockProvider(), confirmations=2, batch_size=1)

        self.assertEqual(result["scanned"], 1)
        self.assertEqual(requested_blocks, [100])
        self.assertEqual(self.cursor()["last_scanned_block"], 100)
        self.assertEqual(self.cursor()["next_block"], 101)

    def test_retry_keeps_block_zero_when_the_initial_confirmed_height_was_zero(self):
        requested_blocks = []

        class FakeBlockProvider:
            latest = 0

            def get_latest_block_number(self):
                return self.latest

            def get_block(self, number):
                requested_blocks.append(number)
                if len(requested_blocks) == 1:
                    raise TimeoutError("synthetic genesis block timeout")
                return {}

        provider = FakeBlockProvider()
        with self.assertRaises(TimeoutError):
            scan_blocks(provider, confirmations=0)
        self.assertTrue(self.store.get("meta", "initialized")["mainnet_cursor_established"])

        provider.latest = 2
        result = scan_blocks(provider, confirmations=0)

        self.assertEqual(requested_blocks, [0, 0, 1, 2])
        self.assertEqual(result["scanned"], 3)
        self.assertEqual(self.cursor()["next_block"], 3)

    def test_lost_redis_does_not_restart_from_the_current_tip(self):
        self.store = MemoryTronStore(initialized=False)
        provider = Mock()
        provider.get_latest_block_number.return_value = 105

        with self.assertRaisesMessage(TronRedisUnavailable, "TRON Redis 持久存储尚未初始化。"):
            scan_blocks(provider, confirmations=2, store=self.store)

        provider.get_block.assert_not_called()
        self.assertIsNone(self.cursor())
        self.assertFalse(TronBlockCursor.objects.exists())

    def test_upgraded_cursor_is_not_reseeded_when_lost_or_reset(self):
        for reset in (False, True):
            with self.subTest(reset=reset):
                self.store = MemoryTronStore()
                self.seed_cursor(100, 99)
                original = self.cursor()
                provider = Mock()
                provider.get_latest_block_number.return_value = 101
                self.assertEqual(scan_blocks(provider, confirmations=2)["scanned"], 0)
                self.assertEqual(self.cursor(), original)
                self.assertTrue(self.store.get("meta", "initialized")["mainnet_cursor_established"])

                if reset:
                    self.seed_cursor(0)
                else:
                    self.store.atomic(lambda txn: txn.rows.pop("cursor"))
                remaining_cursor = self.cursor()
                provider.get_latest_block_number.return_value = 105
                with self.assertRaisesMessage(TronRedisUnavailable, "扫块游标丢失或重置"):
                    scan_blocks(provider, confirmations=2)

                provider.get_block.assert_not_called()
                self.assertEqual(self.cursor(), remaining_cursor)
                self.assertFalse(TronBlockCursor.objects.exists())

    def test_scan_blocks_advances_cursor_for_empty_blocks(self):
        TronAddress.objects.create(address=VALID_ADDRESS)

        class FakeBlockProvider:
            def get_latest_block_number(self):
                return 105

            def get_block(self, number):
                return {"transactions": []}

        self.seed_cursor(100)
        result = scan_blocks(FakeBlockProvider(), confirmations=2, batch_size=10)
        self.assertEqual(result["scanned"], 4)
        self.assertEqual(self.cursor()["next_block"], 104)
        self.assertFalse(self.store.records("events"))
        self.assertEqual(TronTransferEvent.objects.count(), 0)

    def test_shutdown_finishes_current_block_and_leaves_remaining_blocks_to_next_run(self):
        requested_blocks = []

        class FakeBlockProvider:
            def get_latest_block_number(self):
                return 105

            def get_block(self, number):
                requested_blocks.append(number)
                return {"transactions": []}

        self.seed_cursor(100)
        result = scan_blocks(
            FakeBlockProvider(), confirmations=2, batch_size=10, should_stop=lambda: bool(requested_blocks),
        )
        self.assertEqual(requested_blocks, [100])
        self.assertEqual(result["scanned"], 1)
        self.assertEqual(self.cursor()["next_block"], 101)

    def test_scan_blocks_saves_chain_alerts_idempotently(self):
        monitored = TronAddress.objects.create(address=VALID_ADDRESS)
        owner = "41" + "00" * 20
        spender = "41" + "00" * 19 + "01"
        contract = "41" + "00" * 19 + "02"
        block = {
            "transactions": [
                {"txID": "approve", "ret": [{"contractRet": "SUCCESS"}], "raw_data": {"contract": [{
                    "type": "TriggerSmartContract",
                    "parameter": {"value": {
                        "owner_address": owner,
                        "contract_address": contract,
                        "data": "095ea7b3" + ("00" * 12) + spender[2:] + ("ff" * 32),
                    }},
                }]}},
                {"txID": "permissions", "ret": [{"contractRet": "SUCCESS"}], "raw_data": {"contract": [{
                    "type": "AccountPermissionUpdateContract",
                    "parameter": {"value": {
                        "owner_address": owner,
                        "owner": {"threshold": 1, "keys": [{"address": owner, "weight": 1}]},
                        "actives": [],
                    }},
                }]}},
            ],
        }

        class FakeBlockProvider:
            usdt_contract = ""

            def get_latest_block_number(self):
                return 100

            def get_block(self, number):
                return block

        self.seed_cursor(100)
        first = scan_blocks(FakeBlockProvider(), confirmations=0, batch_size=1)
        self.assertEqual(first["alerts"], 2)
        self.assertFalse(TronAlert.objects.exists())
        self.assertEqual(len(self.store.records("alerts")), 2)
        allowance = str((1 << 256) - 1)
        approvals = [
            row for row in self.store.records("alerts") if row["alert_type"] == TronAlert.Type.AUTHORIZATION_CHANGED
        ]
        self.assertEqual([row["current_value"]["amount_raw"] for row in approvals], [allowance])

        latest_permissions = {"owner_permission": {"threshold": 3}}
        self.store.atomic(lambda txn: txn.put("permissions", monitored.pk, {
            "address_value": monitored.address, "snapshot": latest_permissions,
        }))
        self.seed_cursor(100, 99)
        second = scan_blocks(FakeBlockProvider(), confirmations=0, batch_size=1)

        monitored.refresh_from_db()
        self.assertEqual(second["alerts"], 0)
        self.assertEqual(len(self.store.records("alerts")), 2)
        self.assertEqual(self.store.get("permissions", monitored.pk)["snapshot"], latest_permissions)
        self.assertEqual(monitored.permission_snapshot, {})

    def test_provider_reads_outside_transaction_and_commit_rechecks_the_cursor(self):
        fetched = []
        test = self

        class ConcurrentBlockProvider:
            def get_latest_block_number(self):
                test.assertFalse(connection.in_atomic_block)
                return 101

            def get_block(self, number):
                test.assertFalse(connection.in_atomic_block)
                fetched.append(number)
                if number == 100:
                    test.seed_cursor(101, 100)
                return {"transactions": []}

        for single_block, expected_heights, scanned, current in (
            (False, [100, 101], 1, 101), (True, [100], 0, 100),
        ):
            with self.subTest(single_block=single_block):
                self.seed_cursor(100, 99)
                fetched.clear()
                result = scan_blocks(ConcurrentBlockProvider(), batch_size=1, single_block=single_block)

                self.assertEqual(fetched, expected_heights)
                self.assertEqual(result["scanned"], scanned)
                self.assertEqual(result["last_scanned_block"], current)
                self.assertEqual(self.cursor()["next_block"], current + 1)
                self.assertEqual(self.cursor()["last_scanned_block"], current)

    def test_permission_baseline_resets_when_an_address_is_reselected(self):
        monitored = TronAddress.objects.create(address=VALID_ADDRESS)
        self.store.atomic(lambda txn: txn.put("permissions", monitored.pk, {
            "address_value": VALID_ADDRESS, "generation": 0, "snapshot": {"owner_permission": {"threshold": 2}},
        }))
        second_address = hex_to_address("41" + "00" * 19 + "01")
        update_managed_address(monitored, {"address": second_address})
        update_managed_address(monitored, {"address": VALID_ADDRESS})
        owner = "41" + "00" * 20
        provider = Mock(usdt_contract="")
        provider.get_latest_block_number.return_value = 100
        provider.get_block.return_value = {"transactions": [{
            "txID": "permission-changed-after-reselection",
            "ret": [{"contractRet": "SUCCESS"}],
            "raw_data": {"contract": [{
                "type": "AccountPermissionUpdateContract", "parameter": {"value": {
                    "owner_address": owner, "owner": {"threshold": 3},
                }},
            }]},
        }]}

        scan_blocks(provider, confirmations=0)

        alert, = self.store.records("alerts")
        self.assertEqual(alert["previous_value"], {})
        self.assertEqual(self.store.get("permissions", monitored.pk)["generation"], 2)

    def test_block_commit_rolls_back_written_events_alerts_permissions_and_cursor(self):
        previous = {"owner_permission": {"threshold": 1}}
        monitored = TronAddress.objects.create(address=VALID_ADDRESS, permission_snapshot=previous)
        self.seed_cursor(100, 99)
        load_scan_cursor(self.store, 100)
        owner = "41" + "00" * 20
        block = {"transactions": [{
            "txID": "transfer-and-permissions",
            "ret": [{"contractRet": "SUCCESS"}],
            "raw_data": {"contract": [
                {"type": "TransferContract", "parameter": {"value": {
                    "owner_address": owner, "to_address": "41" + "00" * 19 + "01", "amount": 1,
                }}},
                {"type": "AccountPermissionUpdateContract", "parameter": {"value": {
                    "owner_address": owner, "owner": {"threshold": 2},
                }}},
            ]},
        }]}

        class FakeBlockProvider:
            def get_latest_block_number(self):
                return 100

            def get_block(self, number):
                return block

        progress = Mock()
        with patch.object(self.store, "_commit", side_effect=RuntimeError("cursor write failed")):
            with self.assertRaisesRegex(RuntimeError, "cursor write failed"):
                scan_blocks(FakeBlockProvider(), confirmations=0, batch_size=1, on_block_committed=progress)

        monitored.refresh_from_db()
        progress.assert_not_called()
        self.assertEqual(self.cursor()["next_block"], 100)
        self.assertEqual(self.cursor()["last_scanned_block"], 99)
        self.assertEqual(monitored.permission_snapshot, previous)
        self.assertFalse(self.store.records("events"))
        self.assertFalse(self.store.records("alerts"))
        self.assertFalse(self.store.records("permissions"))
        self.assertFalse(TronTransferEvent.objects.exists())
        self.assertFalse(TronAlert.objects.exists())

        with CaptureQueriesContext(connection) as queries:
            result = scan_blocks(FakeBlockProvider(), confirmations=0, batch_size=1, on_block_committed=progress)
        progress.assert_called_once_with(100, 100)
        self.assertTrue(queries.captured_queries)
        self.assertTrue(all(query["sql"].startswith("SELECT") for query in queries.captured_queries))
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["alerts"], 1)
        self.assertEqual(self.store.get("permissions", monitored.pk)["snapshot"]["owner_permission"]["threshold"], 2)

    def test_scan_block_keeps_valid_events_and_advances_cursor_after_malformed_contract(self):
        TronAddress.objects.create(address=VALID_ADDRESS)
        owner = "41" + "00" * 20
        recipient = "41" + "00" * 19 + "01"
        contract = "41" + "00" * 19 + "02"
        tx_id = "AB" * 32
        block = {
            "transactions": [
                {"txID": "bad-approve", "ret": [{"contractRet": "SUCCESS"}], "raw_data": {"contract": [{
                    "type": "TriggerSmartContract",
                    "parameter": {"value": {
                        "owner_address": owner,
                        "contract_address": contract,
                        "data": "095ea7b3" + ("00" * 12) + recipient[2:] + ("zz" * 32),
                    }},
                }]}},
                {"txID": tx_id, "ret": [{"contractRet": "SUCCESS"}], "raw_data": {"contract": [
                    {
                        "type": "TransferContract",
                        "parameter": {"value": {"owner_address": owner, "to_address": recipient, "amount": 1}},
                    },
                    {
                        "type": "TransferContract",
                        "parameter": {"value": {"owner_address": owner, "to_address": recipient, "amount": 2}},
                    },
                ]}},
            ],
        }

        class BrokenBlockProvider:
            def get_latest_block_number(self):
                return 100

            def get_block(self, number):
                return block

        self.seed_cursor(100)
        result = scan_blocks(BrokenBlockProvider(), confirmations=0, batch_size=1)

        self.assertEqual(result["matched"], 2)
        self.assertEqual(self.cursor()["next_block"], 101)
        self.assertEqual(self.cursor()["last_scanned_block"], 100)
        events = self.store.records("events")
        self.assertEqual([(event["tx_id"], event["event_index"]) for event in events], [(tx_id, 0), (tx_id, 1)])
        self.assertEqual(self.store.get("events_by_tx", tx_id.lower()), {"event_ids": [event["id"] for event in events]})
        self.assertEqual(self.store.get("event_index", f"{tx_id.lower()}:0"), {"id": events[0]["id"]})
        self.assertFalse(self.store.records("alerts"))
        self.assertFalse(TronTransferEvent.objects.exists())
        self.assertFalse(TronAlert.objects.exists())
