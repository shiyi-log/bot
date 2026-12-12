import os
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from botcore.models import BotSettings, TelegramBot, TelegramUser, TronAddress, TronSubscription
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.monitoring import poll_enabled_addresses
from botcore.tron.providers import DEFAULT_USDT_CONTRACT, TronGridProvider
from botcore.tron.redis_store import TronRedisDiagnostic, TronRedisUnavailable

ADDRESS = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"
MONITOR_COMMAND = "botcore.management.commands.monitor_tron"
ACCOUNT = {"data": [{
    "balance": 1_500_000,
    "trc20": [{DEFAULT_USDT_CONTRACT: "2500000"}],
    "owner_permission": {"threshold": 1},
}]}
TRANSACTIONS = {"data": [{"txID": "ab" * 32}]}
RESOURCES = {"EnergyLimit": "200", "EnergyUsed": 40, "freeNetLimit": 600}


class SnapshotValidationTests(TestCase):
    def setUp(self):
        self.address = TronAddress.objects.create(address=ADDRESS)
        self.provider = TronGridProvider("https://example.test", "fake")
        self.store = MemoryTronStore()
        self.enterContext(patch("botcore.tron.monitoring.get_tron_store", return_value=self.store))
        self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError))

    def poll(self, account=ACCOUNT, transactions=TRANSACTIONS, resources=RESOURCES):
        with (
            patch.object(self.provider, "_get", side_effect=[account, transactions]),
            patch.object(self.provider, "_post", return_value=resources),
        ):
            result = poll_enabled_addresses(self.provider)
        self.address.refresh_from_db()
        return result

    def test_error_at_any_endpoint_preserves_complete_snapshot_and_recovery_is_silent(self):
        bot = TelegramBot.objects.create(name="Bot", telegram_id=101, enabled=True)
        TronSubscription.objects.create(
            bot=bot, telegram_bot_id=bot.telegram_id, user=TelegramUser.objects.create(telegram_id=202),
            address=self.address, energy_threshold=1, resource_started_at=timezone.now(),
        )
        self.assertEqual(self.poll()["updated"], 1)
        self.assertEqual(self.address.resource_snapshot["energy_available"], 160)
        for error in (
            {"account": {"success": False, "data": [], "message": "private"}},
            {"account": {"data": [{"trc20": [{DEFAULT_USDT_CONTRACT: "2500000"}, {DEFAULT_USDT_CONTRACT: "0"}]}]}},
            {"account": {"data": [{"trc20": [{DEFAULT_USDT_CONTRACT: "0"}, {DEFAULT_USDT_CONTRACT: "2500000"}]}]}},
            {"transactions": {"error": "private", "data": []}},
            {"resources": {"Error": "private"}},
            {"resources": {"assetNetUsed": [{"key": "1000001", "value": -1}]}},
            {"resources": {"code": "SERVER_BUSY"}},
        ):
            with self.subTest(endpoint=next(iter(error))):
                baseline = self.store.get("resource_baselines", self.address.pk)
                sampled_at = self.address.resource_sampled_at
                self.assertEqual(self.poll(**error), {"checked": 1, "updated": 0, "errors": 1})
                self.assertEqual(self.address.status, TronAddress.Status.ERROR)
                self.assertNotIn("private", self.address.last_error)
                self.assertEqual(self.address.balance_sun, 1_500_000)
                self.assertEqual(self.address.usdt_balance_sun, 2_500_000)
                self.assertEqual(self.address.last_transaction_id, "ab" * 32)
                self.assertEqual(self.address.permission_snapshot["owner_permission"]["threshold"], 1)
                self.assertEqual(self.address.resource_snapshot, baseline["value"])
                self.assertEqual(self.address.resource_sampled_at, sampled_at)
                self.assertEqual(self.store.get("resource_baselines", self.address.pk), baseline)
                self.assertEqual(self.poll()["updated"], 1)
                self.assertEqual(self.address.status, TronAddress.Status.OK)
                self.assertEqual(self.address.last_error, "")
                self.assertEqual(self.store.records("alerts"), [])
                self.assertEqual(self.store.records("notifications"), [])

    def test_success_codes_allow_normal_snapshot_updates(self):
        for code in (0, "0", 200, "200", "SUCCESS"):
            with self.subTest(code=code):
                self.assertEqual(self.poll(resources={**RESOURCES, "code": code})["updated"], 1)
                self.assertEqual(self.address.resource_snapshot["energy_available"], 160)

    def test_snapshot_matches_only_the_exact_configured_token_address(self):
        contract = DEFAULT_USDT_CONTRACT
        other = contract[:1] + contract[1:].swapcase()
        for balances, expected in (
            ([{other: "99"}], 0),
            ([{contract: "12"}, {other: "99"}], 12),
            ([{other: "99"}, {contract: "12"}], 12),
        ):
            with self.subTest(balances=balances):
                self.assertEqual(self.poll(account={"data": [{"trc20": balances}]})["updated"], 1)
                self.assertEqual(self.address.usdt_balance_sun, expected)

    def test_asset_bandwidth_accepts_http_entries_and_legacy_maps(self):
        for limits, used in (
            ([{"key": "1000001", "value": "40"}], [{"key": "1000001", "value": 0}]),
            ({"1000001": 40}, {"1000001": "0"}),
        ):
            with self.subTest(limits=limits):
                resources = {**RESOURCES, "assetNetLimit": limits, "assetNetUsed": used}
                self.assertEqual(self.poll(resources=resources)["updated"], 1)
                self.assertEqual(self.address.resource_snapshot["asset_net_limit"], {"1000001": 40})
                self.assertEqual(self.address.resource_snapshot["asset_net_used"], {"1000001": 0})
                self.assertEqual(self.address.resource_snapshot["energy_available"], 160)
        self.assertEqual(self.poll(resources={"assetNetUsed": [], "assetNetLimit": []})["updated"], 1)
        self.assertEqual(self.address.resource_snapshot["asset_net_used"], {})
        self.assertEqual(self.address.resource_snapshot["asset_net_limit"], {})

    def test_malformed_snapshot_fields_never_create_a_baseline(self):
        for overrides in (
            {"account": {}}, {"account": {"data": [None]}}, {"account": {"data": [{"balance": False}]}},
            {"account": {"data": [{"balance": 2**63}]}}, {"account": {"data": [{"trc20": {}}]}},
            {"account": {"data": [{"trc20": [None]}]}},
            {"account": {"data": [{"trc20": [{DEFAULT_USDT_CONTRACT: 1.5}]}]}},
            {"account": {"data": [{"active_permission": [{}], "owner_permission": {"keys": [None]}}]}},
            {"account": {"data": [{"owner_permission": {"threshold": "bad"}}]}},
            {"account": {"data": [{"owner_permission": {"keys": [{"weight": False}]}}]}},
            {"account": {"data": [{"message": "busy"}]}},
            {"transactions": {"data": {}}}, {"transactions": {"data": [{}]}},
            {"transactions": {"data": [{"txID": 3}]}}, {"transactions": {"data": [{"txID": "x" * 129}]}},
            {"resources": []}, {"resources": {"EnergyUsed": "bad"}}, {"resources": {"NetLimit": -1}},
            {"resources": {"assetNetLimit": {"2": None}}}, {"resources": {"statusCode": 500}},
            {"resources": {"assetNetUsed": [None]}},
            {"resources": {"assetNetUsed": [{"key": "2"}]}},
            {"resources": {"assetNetUsed": [{"key": "", "value": 1}]}},
            {"resources": {"assetNetUsed": [{"key": "2", "value": False}]}},
            {"resources": {"assetNetLimit": [{"key": "2", "value": 1}, {"key": "2", "value": 2}]}},
            {"resources": {"code": "SERVER_BUSY", "message": "busy"}},
            {"resources": {"code": 503}},
            {"resources": {"code": False}},
        ):
            with self.subTest(overrides=overrides):
                self.assertEqual(self.poll(**overrides)["errors"], 1)
                self.assertEqual(self.address.status, TronAddress.Status.ERROR)
                self.assertEqual(self.address.resource_snapshot, {})
                self.assertEqual(self.store.records("resource_baselines"), [])

    def test_empty_account_and_empty_transaction_history_are_valid(self):
        self.assertEqual(self.poll({"data": [], "success": True}, {"data": []}, {})["updated"], 1)
        self.assertEqual(self.address.balance_sun, 0)
        self.assertEqual(self.address.usdt_balance_sun, 0)
        self.assertEqual(self.address.last_transaction_id, "")
        self.assertEqual(self.address.resource_snapshot["energy_available"], 0)
        self.assertEqual(self.store.records("alerts"), [])


@override_settings(TRON_REDIS_URL="", REDIS_URL="")
@patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "1", "TRONGRID_API_KEY": ""})
class MonitorCommandTests(TestCase):
    def setUp(self):
        BotSettings.objects.create(tron_monitor_enabled=True, tron_api_key="synthetic", tron_poll_interval=5)
        self.address = TronAddress.objects.create(address=ADDRESS)
        self.open_url = self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError))

    def test_missing_or_uninitialized_store_rejects_manual_and_single_poll_before_fetch(self):
        for url, diagnostic in (
            ("", TronRedisDiagnostic.MISSING_URL),
            ("redis://example.test/0", TronRedisDiagnostic.UNINITIALIZED),
        ):
            with (
                self.subTest(diagnostic=diagnostic),
                self.settings(TRON_REDIS_URL=url),
                patch("botcore.tron.redis_store._open_store", return_value=MemoryTronStore(initialized=False)),
            ):
                response = self.client.post(f"/api/tron/addresses/{self.address.pk}/check/")
                self.assertEqual(response.status_code, 503)
                with self.assertRaisesMessage(CommandError, diagnostic.value):
                    call_command("monitor_tron", "--once", stdout=StringIO(), stderr=StringIO())
                self.open_url.assert_not_called()
                self.address.refresh_from_db()
                self.assertIsNone(self.address.last_checked_at)

    def test_continuous_monitor_waits_for_ready_store_then_recovers(self):
        stderr = StringIO()
        with (
            patch("botcore.tron.monitoring.get_tron_store", side_effect=[
                TronRedisUnavailable("private"), MemoryTronStore(),
            ]),
            patch.object(TronGridProvider, "_get", side_effect=[ACCOUNT, TRANSACTIONS]) as fetch,
            patch.object(TronGridProvider, "_post", return_value=RESOURCES),
            patch(f"{MONITOR_COMMAND}.time.sleep", side_effect=[None, KeyboardInterrupt]),
        ):
            call_command("monitor_tron", stdout=StringIO(), stderr=stderr)
        self.assertEqual(fetch.call_count, 2)
        self.assertIn("Redis", stderr.getvalue())
        self.assertNotIn("private", stderr.getvalue())
        self.address.refresh_from_db()
        self.assertEqual(self.address.status, TronAddress.Status.OK)

    def test_redis_write_failure_stops_the_batch_without_fetching_the_next_address(self):
        TronAddress.objects.create(address=DEFAULT_USDT_CONTRACT)
        store = MemoryTronStore()
        with (
            patch("botcore.tron.monitoring.get_tron_store", return_value=store),
            patch.object(store, "atomic", side_effect=TronRedisUnavailable("private")),
            patch.object(TronGridProvider, "_get", side_effect=[ACCOUNT, TRANSACTIONS]) as fetch,
            patch.object(TronGridProvider, "_post", return_value=RESOURCES),
            self.assertRaisesMessage(CommandError, "Redis") as failure,
        ):
            call_command("monitor_tron", "--once", stdout=StringIO(), stderr=StringIO())
        self.assertNotIn("private", str(failure.exception))
        self.assertEqual(fetch.call_count, 2)
        self.assertFalse(TronAddress.objects.filter(last_checked_at__isnull=False).exists())

    def test_continuous_monitor_reloads_switch_interval_endpoint_and_effective_keys(self):
        waits = []

        def sleep(seconds):
            waits.append(seconds)
            if len(waits) == 1:
                BotSettings.objects.update(tron_monitor_enabled=False, tron_poll_interval=120)
            elif len(waits) == 2:
                BotSettings.objects.update(tron_monitor_enabled=True, tron_poll_interval=10)
            elif len(waits) == 3:
                BotSettings.objects.update(tron_api_url="https://custom.test/")
            elif len(waits) == 4:
                BotSettings.objects.update(tron_api_key="", tron_api_key_env_var="ALT_TRON_KEY")
            else:
                raise KeyboardInterrupt

        with (
            patch.dict(os.environ, {"ALT_TRON_KEY": "next,another"}),
            patch(f"{MONITOR_COMMAND}.poll_enabled_addresses", return_value={
                "checked": 1, "updated": 1, "errors": 0,
            }) as poll,
            patch(f"{MONITOR_COMMAND}.time.sleep", side_effect=sleep),
        ):
            call_command("monitor_tron", stdout=StringIO(), stderr=StringIO())
        self.assertEqual(waits, [5, 120, 10, 10, 10])
        first, resumed, moved, rekeyed = [item.args[0] for item in poll.call_args_list]
        self.assertIs(first, resumed)
        self.assertIsNot(first, moved)
        self.assertEqual(moved.api_url, "https://custom.test")
        self.assertEqual(moved.api_keys, ["synthetic"])
        self.assertIsNot(moved, rekeyed)
        self.assertEqual(rekeyed.api_keys, ["next", "another"])

    def test_continuous_monitor_initially_disabled_waits_until_configured(self):
        BotSettings.objects.update(tron_monitor_enabled=False, tron_api_key="")

        def sleep(seconds):
            if not BotSettings.objects.get().tron_monitor_enabled:
                BotSettings.objects.update(tron_monitor_enabled=True, tron_api_key="synthetic")
                return
            raise KeyboardInterrupt

        with (
            patch(f"{MONITOR_COMMAND}.poll_enabled_addresses", return_value={
                "checked": 0, "updated": 0, "errors": 0,
            }) as poll,
            patch(f"{MONITOR_COMMAND}.time.sleep", side_effect=sleep),
        ):
            call_command("monitor_tron", stdout=StringIO(), stderr=StringIO())
        poll.assert_called_once()
