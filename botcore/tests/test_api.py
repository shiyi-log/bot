import os
from unittest.mock import patch

from django.conf import settings
from django.core.cache import caches
from django.test import TestCase, override_settings
from django.utils.module_loading import import_string
from redis.exceptions import ConnectionError, TimeoutError
from rest_framework.test import APIClient

from botcore.crypto import decrypt_text, encrypt_text
from botcore.models import BotSettings, TelegramBot, TelegramGroup, TelegramGroupMember, TelegramUser, TronAddress, TronAlert
from botcore.api.bot.serializers import TelegramBotSerializer

VALID_ADDRESS = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"


@override_settings(CACHES={
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "dashboard-log-test"},
    "dashboard": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "dashboard-test", "TIMEOUT": 10},
})
class DashboardCacheTests(TestCase):
    url = "/api/dashboard/summary/"

    def setUp(self):
        for alias in ("default", "dashboard"):
            caches[alias].clear()
            self.addCleanup(caches[alias].clear)

    def test_cache_hit_preserves_snapshot_time_and_reads_switches_live(self):
        bot = TelegramBot.objects.create(name="Test bot", enabled=False)
        first = self.client.get(self.url)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["telegram_users"], 0)
        self.assertFalse(first.json()["bot_enabled"])
        self.assertFalse(first.json()["tron_monitor_enabled"])

        TelegramUser.objects.create(telegram_id=10)
        TelegramBot.objects.filter(pk=bot.pk).update(enabled=True)
        BotSettings.objects.filter(singleton_key=1).update(tron_monitor_enabled=True)
        with patch.object(TelegramUser.objects, "count", side_effect=AssertionError("cache hit queried users")):
            hit = self.client.get(self.url).json()
        self.assertEqual(hit["telegram_users"], 0)
        self.assertEqual(hit["generated_at"], first.json()["generated_at"])
        self.assertTrue(hit["bot_enabled"])
        self.assertTrue(hit["tron_monitor_enabled"])

        caches["dashboard"].clear()
        self.assertEqual(self.client.get(self.url).json()["telegram_users"], 1)

    def test_failed_redis_reads_skip_write_and_limit_redacted_warnings(self):
        TelegramUser.objects.create(telegram_id=10)
        with (
            patch.object(caches["dashboard"], "get", side_effect=ConnectionError("fake-secret redis URL")),
            patch.object(caches["dashboard"], "set") as write,
            self.assertLogs("botcore.services.dashboard", level="WARNING") as logs,
        ):
            for _ in range(2):
                response = self.client.get(self.url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["telegram_users"], 1)
        write.assert_not_called()
        self.assertEqual(len(logs.output), 1)
        self.assertIn("operation=read error_type=ConnectionError", logs.output[0])
        self.assertNotIn("fake-secret", logs.output[0])

    def test_failed_redis_write_returns_fresh_data(self):
        TronAddress.objects.create(address=VALID_ADDRESS, balance_sun=9, status=TronAddress.Status.ERROR)
        with (
            patch.object(caches["dashboard"], "set", side_effect=TimeoutError("fake-secret")),
            self.assertLogs("botcore.services.dashboard", level="WARNING") as logs,
        ):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["active_tron_addresses"], 1)
        self.assertEqual(response.json()["total_balance_sun"], 9)
        self.assertEqual(response.json()["tron_errors"], 1)
        self.assertIn("operation=write error_type=TimeoutError", logs.output[0])
        self.assertNotIn("fake-secret", logs.output[0])

    @override_settings(CACHES={
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "dashboard-log-test"},
        "dashboard": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": "redis://:fake-password@example.test/0?unknown_option=yes",
        },
    })
    def test_invalid_redis_options_degrade_and_debug_settings_hide_url(self):
        with self.assertLogs("botcore.services.dashboard", level="WARNING") as logs:
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("operation=read error_type=TypeError", logs.output[0])
        self.assertNotIn("fake-password", logs.output[0])

        filter_class = import_string(settings.DEFAULT_EXCEPTION_REPORTER_FILTER)
        safe_caches = filter_class().get_safe_settings()["CACHES"]
        self.assertEqual(safe_caches["dashboard"]["LOCATION"], filter_class.cleansed_substitute)
        self.assertIn("fake-password", settings.CACHES["dashboard"]["LOCATION"])


class ApiContractTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_resource_defaults_round_trip_without_losing_integer_precision(self):
        energy = "tron_default_energy_threshold"
        bandwidth = "tron_default_bandwidth_threshold"
        original = self.client.get("/api/settings/").json()
        self.assertEqual((original[energy], original[bandwidth]), ("1", "1"))
        response = self.client.patch("/api/settings/", {
            energy: "9223372036854775807", bandwidth: 2**53 - 1,
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.data[energy], response.data[bandwidth]), ("9223372036854775807", "9007199254740991"))
        response = self.client.patch("/api/settings/", {bandwidth: "0"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.client.patch("/api/settings/", {"tron_poll_interval": 45}, format="json")
        saved = self.client.get("/api/settings/").json()
        self.assertEqual((saved[energy], saved[bandwidth]), ("9223372036854775807", "0"))
        self.assertEqual(saved["tron_poll_interval"], 45)

    def test_invalid_resource_default_prevents_partial_update(self):
        for invalid in (
            True, False, None, 1.0, 1.5, -1, 2**53, "", "-1", "+1", " 1", "1 ", "01", "１２",
            "1e3", "1.0", "abc", "9223372036854775808", "9" * 100,
        ):
            with self.subTest(invalid=invalid):
                response = self.client.patch("/api/settings/", {
                    "tron_default_energy_threshold": 210, "tron_default_bandwidth_threshold": invalid,
                }, format="json")
                self.assertEqual(response.status_code, 400)
                self.assertIn("tron_default_bandwidth_threshold", response.data)
        saved = BotSettings.load()
        self.assertEqual((saved.tron_default_energy_threshold, saved.tron_default_bandwidth_threshold), (1, 1))

    def test_settings_get_and_patch(self):
        response = self.client.get("/api/settings/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["tron_api_url"], "https://api.trongrid.io")
        self.assertEqual(response.data["tron_api_key_env_var"], "TRONGRID_API_KEY")
        self.assertFalse(response.data["tron_api_key_configured"])
        self.assertEqual(response.data["tron_api_key_previews"], [])
        self.assertIsNone(response.data["tron_api_key_source"])
        self.assertNotIn("tron_api_key", response.data)
        response = self.client.patch("/api/settings/", {
            "tron_api_key": "alpha-secret,beta-secret",
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("tron_api_key", response.data)
        self.assertEqual(response.data["tron_api_key_preview"], "alp***ret")
        self.assertTrue(response.data["tron_api_key_configured"])
        response = self.client.patch("/api/settings/", {
            "tron_api_url": "https://api.example.test/tron/",
            "tron_api_key_env_var": "CUSTOM_TRON_KEY",
            "tron_poll_interval": 45,
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["tron_api_url"], "https://api.example.test/tron")
        self.assertEqual(response.data["tron_api_key_env_var"], "CUSTOM_TRON_KEY")
        self.assertEqual(response.data["tron_poll_interval"], 45)
        self.assertNotIn("welcome_message", response.data)

        invalid = self.client.patch("/api/settings/", {
            "tron_api_key_env_var": "not-a-valid-name",
        }, format="json")
        self.assertEqual(invalid.status_code, 400)

    def test_settings_list_masked_keys_and_append_in_order_without_duplicates(self):
        url = "/api/settings/"
        stored_keys = "alpha-fixture,xy；beta-fixture\nalpha-fixture"
        BotSettings.objects.create(tron_api_key=stored_keys)

        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["tron_api_key_source"], "stored")
        self.assertEqual(response.data["tron_api_key_previews"], ["alp***ure", "**", "bet***ure"])
        self.assertEqual(response.data["tron_api_key_preview"], "alp***ure")

        payload = {"tron_api_key_append": "beta-fixture; gamma-fixture, delta-fixture\nxy"}
        for _ in range(2):
            response = self.client.patch(url, payload, format="json")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["tron_api_key_previews"], [
                "alp***ure", "**", "bet***ure", "gam***ure", "del***ure",
            ])
            self.assertNotIn("tron_api_key", response.data)
            self.assertNotIn("tron_api_key_append", response.data)
            self.assertNotIn("gamma-fixture", response.content.decode())
        self.assertEqual(
            BotSettings.load().tron_api_key,
            "alpha-fixture\nxy\nbeta-fixture\ngamma-fixture\ndelta-fixture",
        )

    @patch.dict(os.environ, {"TRONGRID_API_KEY": "abc,fixture-environment-key"})
    def test_settings_append_keeps_environment_fallback_out_of_storage(self):
        url = "/api/settings/"
        response = self.client.get(url)
        self.assertEqual(response.data["tron_api_key_source"], "environment")
        self.assertEqual(response.data["tron_api_key_preview"], "***")
        self.assertEqual(response.data["tron_api_key_previews"], ["***", "fix***key"])

        response = self.client.patch(url, {"tron_api_key_append": "fixture-stored-key"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["tron_api_key_source"], "stored")
        self.assertEqual(response.data["tron_api_key_previews"], ["fix***key"])
        self.assertEqual(BotSettings.load().tron_api_key, "fixture-stored-key")

        response = self.client.patch(url, {"tron_api_key": ""}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["tron_api_key_source"], "environment")
        self.assertEqual(response.data["tron_api_key_previews"], ["***", "fix***key"])
        self.assertEqual(BotSettings.load().tron_api_key, "")

    def test_settings_reject_ambiguous_or_invalid_append_without_writing(self):
        BotSettings.objects.create(tron_api_key="original-fixture")
        for extra in ({"tron_api_key": ""}, {"tron_poll_interval": 4}):
            response = self.client.patch("/api/settings/", {
                "tron_api_key_append": "appended-fixture",
                **extra,
            }, format="json")
            self.assertEqual(response.status_code, 400)
            self.assertEqual(BotSettings.load().tron_api_key, "original-fixture")

    def test_settings_patch_merges_appends_from_stale_reads(self):
        url = "/api/settings/"
        stale = BotSettings.objects.create(tron_api_key="original-fixture")
        with patch.object(BotSettings, "load", return_value=stale):
            for payload in (
                {"tron_api_key_append": "first-fixture"},
                {"tron_api_key_append": "second-fixture"},
                {"tron_poll_interval": 45},
            ):
                response = self.client.patch(url, payload, format="json")
                self.assertEqual(response.status_code, 200)
        current = BotSettings.load()
        self.assertEqual(current.tron_api_key, "original-fixture\nfirst-fixture\nsecond-fixture")
        self.assertEqual(current.tron_poll_interval, 45)

    def test_telegram_settings_hide_hash_and_preserve_omitted_hash(self):
        response = self.client.patch("/api/settings/", {
            "telegram_api_id": "123456",
            "telegram_api_hash": "fake-telegram-api-hash",
        }, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["telegram_api_id"], "123456")
        self.assertTrue(response.data["telegram_api_hash_configured"])
        self.assertEqual(response.data["telegram_api_hash_preview"], "fak***ash")
        self.assertNotIn("telegram_api_hash", response.data)

        response = self.client.patch("/api/settings/", {"tron_poll_interval": 45}, format="json")

        self.assertTrue(response.data["telegram_api_hash_configured"])
        self.assertEqual(BotSettings.load().telegram_api_hash_plain, "fake-telegram-api-hash")

    def test_telegram_settings_clear_database_hash_and_fall_back_to_environment(self):
        settings = BotSettings.load()
        settings.telegram_api_id = "123456"
        settings.telegram_api_hash = "fake-database-api-hash"
        settings.save()

        with patch.dict(os.environ, {
            "TELEGRAM_API_ID": "654321",
            "TELEGRAM_API_HASH": "fake-environment-api-hash",
        }, clear=False):
            response = self.client.patch("/api/settings/", {
                "telegram_api_id": "",
                "telegram_api_hash": "",
            }, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["telegram_api_id"], "654321")
        self.assertTrue(response.data["telegram_api_hash_configured"])
        self.assertEqual(response.data["telegram_api_hash_preview"], "fak***ash")
        self.assertNotIn("telegram_api_hash", response.data)
        settings.refresh_from_db()
        self.assertEqual(settings.telegram_api_id, "")
        self.assertEqual(settings.telegram_api_hash, "")

    def test_telegram_settings_database_values_take_precedence_over_environment(self):
        settings = BotSettings.load()
        settings.telegram_api_id = "123456"
        settings.telegram_api_hash = "database-api-hash"
        settings.save()

        with patch.dict(os.environ, {
            "TELEGRAM_API_ID": "654321",
            "TELEGRAM_API_HASH": "environment-api-hash",
        }, clear=False):
            response = self.client.get("/api/settings/")

        self.assertEqual(response.data["telegram_api_id"], "123456")
        self.assertEqual(response.data["telegram_api_hash_preview"], "dat***ash")
        self.assertNotIn("telegram_api_hash", response.data)

    def test_telegram_api_id_rejects_invalid_non_numeric_value(self):
        response = self.client.patch("/api/settings/", {
            "telegram_api_id": "not-a-number",
        }, format="json")

        self.assertEqual(response.status_code, 400)

    @override_settings(CACHES={
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
        "dashboard": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"},
    })
    def test_user_filter_group_list_and_dashboard(self):
        TelegramUser.objects.create(telegram_id=10, username="active", is_active=True)
        TelegramUser.objects.create(telegram_id=11, username="disabled", is_active=False)
        TelegramGroup.objects.create(telegram_id=-10, title="Test", group_type="group")
        users = self.client.get("/api/users/", {"is_active": "true"})
        self.assertEqual(users.status_code, 200)
        self.assertEqual(users.data["count"], 1)
        self.assertEqual(self.client.get("/api/groups/").data["count"], 1)
        summary = self.client.get("/api/dashboard/summary/")
        self.assertEqual(summary.status_code, 200)
        self.assertEqual(summary.data["telegram_users"], 2)
        self.assertEqual(summary.data["telegram_groups"], 1)

    def test_tron_address_crud_and_validation(self):
        created = self.client.post("/api/tron/addresses/", {"address": VALID_ADDRESS, "label": "Treasury"}, format="json")
        self.assertEqual(created.status_code, 201)
        address_id = created.data["id"]
        patched = self.client.patch(f"/api/tron/addresses/{address_id}/", {"enabled": False}, format="json")
        self.assertEqual(patched.status_code, 200)
        self.assertFalse(patched.data["enabled"])
        invalid = self.client.post("/api/tron/addresses/", {"address": "T" + "x" * 33}, format="json")
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(self.client.delete(f"/api/tron/addresses/{address_id}/").status_code, 204)

    def test_tron_address_check_is_fail_closed_without_network_flag(self):
        created = TronAddress.objects.create(address=VALID_ADDRESS)
        with patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "0"}, clear=False):
            response = self.client.post(f"/api/tron/addresses/{created.id}/check/")
        self.assertEqual(response.status_code, 503)

    def test_tron_alerts_are_read_only_searchable_and_filterable(self):
        address = TronAddress.objects.create(address=VALID_ADDRESS, label="Treasury")
        TronAlert.objects.create(
            address=address,
            alert_type=TronAlert.Type.AUTHORIZATION_CHANGED,
            tx_id="approval-tx",
            current_value={"spender_address": VALID_ADDRESS, "amount_raw": "7"},
        )
        transfer = TronAlert.objects.create(
            address=address, alert_type=TronAlert.Type.TRC10_TRANSFER, tx_id="ab" * 32,
            current_value={
                "from_address": VALID_ADDRESS, "to_address": VALID_ADDRESS,
                "token_id": "1000001", "amount_raw": "9007199254740993",
            },
        )

        response = self.client.get("/api/tron/alerts/", {
            "address": address.id,
            "alert_type": TronAlert.Type.AUTHORIZATION_CHANGED,
            "search": "Treasury",
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["address_value"], VALID_ADDRESS)
        self.assertEqual(response.data["results"][0]["address_label"], "Treasury")
        trc10 = self.client.get("/api/tron/alerts/", {"alert_type": "trc10_transfer"})
        self.assertEqual(trc10.status_code, 200)
        row, = trc10.data["results"]
        self.assertEqual(row["id"], transfer.pk)
        self.assertEqual(row["current_value"], transfer.current_value)
        self.assertEqual(self.client.post("/api/tron/alerts/", {}, format="json").status_code, 405)

    def test_group_member_list_can_be_filtered_by_group(self):
        user = TelegramUser.objects.create(telegram_id=100, username="speaker")
        group = TelegramGroup.objects.create(telegram_id=-100, title="Group", group_type="supergroup")
        bot = TelegramBot.objects.create(name="Main", token_env_var="MAIN_BOT_TOKEN")
        TelegramGroupMember.objects.create(
            bot=bot,
            group=group,
            user=user,
            username="speaker",
            first_name="Speaker",
            message_count=3,
        )

        response = self.client.get("/api/members/", {"group": group.id})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["telegram_user_id"], 100)
        self.assertEqual(response.data["results"][0]["group_telegram_id"], -100)
        self.assertEqual(response.data["results"][0]["bot_name"], "Main")

        groups = self.client.get("/api/groups/")
        self.assertEqual(groups.data["results"][0]["member_count"], 1)

    def test_large_telegram_ids_keep_precision_in_directory_responses_and_filters(self):
        user = TelegramUser.objects.create(telegram_id=9007199254740993, username="large_user")
        group = TelegramGroup.objects.create(
            telegram_id=-9223372036854775808, title="Large group", group_type="supergroup",
        )
        safe_user = TelegramUser.objects.create(telegram_id=9007199254740991, username="safe_user")
        bot = TelegramBot.objects.create(name="Directory bot")
        member = TelegramGroupMember.objects.create(bot=bot, group=group, user=user)

        for endpoint, object_id, expected in (
            ("users", user.pk, str(user.telegram_id)),
            ("users", safe_user.pk, safe_user.telegram_id),
            ("groups", group.pk, str(group.telegram_id)),
        ):
            with self.subTest(endpoint=endpoint, object_id=object_id):
                response = self.client.get(f"/api/{endpoint}/{object_id}/")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["telegram_id"], expected)

        response = self.client.get("/api/members/", {
            "user__telegram_id": str(user.telegram_id),
            "group__telegram_id": str(group.telegram_id),
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)
        result = response.json()["results"][0]
        self.assertEqual(result["id"], member.pk)
        self.assertEqual(result["group"], group.pk)
        self.assertEqual(result["user"], user.pk)
        self.assertEqual(result["group_telegram_id"], str(group.telegram_id))
        self.assertEqual(result["telegram_user_id"], str(user.telegram_id))

    def test_bot_and_button_crud_do_not_expose_token_values(self):
        created = self.client.post("/api/bots/", {
            "name": "Support",
            "token_env_var": "SUPPORT_BOT_TOKEN",
            "enabled": True,
            "welcome_message": "Hi {first_name}",
        }, format="json")
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.data["button_count"], 0)
        self.assertNotIn("token", created.data)
        self.assertEqual(created.data["token_env_var"], "SUPPORT_BOT_TOKEN")

        button = self.client.post("/api/bot-buttons/", {
            "bot": created.data["id"],
            "text": "Help",
            "url": "https://example.com/help",
            "row": 1,
            "position": 1,
            "enabled": True,
        }, format="json")
        self.assertEqual(button.status_code, 201)
        listed = self.client.get("/api/bot-buttons/", {"bot": created.data["id"]})
        self.assertEqual(listed.data["count"], 1)
        self.assertEqual(listed.data["results"][0]["text"], "Help")

    @patch("botcore.bot.transport.TelegramBotAPITransport.get_me")
    def test_bot_directory_reads_and_searches_the_saved_telegram_profile(self, get_me):
        bot = TelegramBot.objects.create(
            name="Local alias", telegram_name="Public profile", username="public_bot",
            telegram_id=9007199254740993, enabled=True,
        )
        TelegramBot.objects.create(name="Other bot")

        for term in ("Public profile", "Local alias"):
            with self.subTest(term=term):
                response = self.client.get("/api/bots/", {"search": term})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data["count"], 1)
                profile = response.data["results"][0]
                self.assertEqual(profile["id"], bot.pk)
                self.assertEqual(profile["telegram_name"], "Public profile")
                self.assertEqual(profile["telegram_id"], "9007199254740993")

        detail_url = f"/api/bots/{bot.pk}/"
        response = self.client.patch(detail_url, {
            "name": "Renamed alias", "telegram_name": "Unverified name",
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["name"], "Renamed alias")
        self.assertEqual(response.data["telegram_name"], "Public profile")
        self.assertEqual(response.data["username"], "public_bot")
        get_me.assert_not_called()

    def test_bot_large_id_round_trip_preserves_validation_and_null(self):
        telegram_id = "9223372036854775807"
        payload = {"name": "Large ID bot", "telegram_id": telegram_id}
        created = self.client.post("/api/bots/", payload, format="json")
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["telegram_id"], telegram_id)
        bot = TelegramBot.objects.get(pk=created.json()["id"])
        self.assertEqual(bot.telegram_id, int(telegram_id))

        duplicate = self.client.post("/api/bots/", {**payload, "name": "Duplicate ID"}, format="json")
        self.assertEqual(duplicate.status_code, 400)
        self.assertIn("telegram_id", duplicate.json())

        url = f"/api/bots/{bot.pk}/"
        overflow = self.client.patch(url, {"telegram_id": "9223372036854775808"}, format="json")
        self.assertEqual(overflow.status_code, 400)
        self.assertIn("telegram_id", overflow.json())
        self.assertEqual(self.client.get(url).json()["telegram_id"], telegram_id)

        cleared = self.client.patch(url, {"telegram_id": None}, format="json")
        self.assertEqual(cleared.status_code, 200)
        self.assertIsNone(cleared.json()["telegram_id"])

    @override_settings(DEBUG=False)
    def test_bot_start_and_stop_configuration_logs_at_info_after_commit(self):
        bot = TelegramBot.objects.create(name="Synthetic bot", enabled=False)
        url = f"/api/bots/{bot.pk}/"

        with self.assertLogs("botcore.views", level="INFO") as logs:
            for enabled in (True, False):
                with self.captureOnCommitCallbacks(execute=True):
                    response = self.client.patch(url, {"enabled": enabled}, format="json")
                self.assertEqual(response.status_code, 200)
                self.assertIs(response.data["enabled"], enabled)

        self.assertEqual(
            [record.getMessage() for record in logs.records],
            [
                f"bot.enabled_saved bot_id={bot.pk} enabled=true 已保存机器人启动配置。",
                f"bot.enabled_saved bot_id={bot.pk} enabled=false 已保存机器人停止配置。",
            ],
        )
        self.assertEqual([record.levelname for record in logs.records], ["INFO", "INFO"])

        with self.assertNoLogs("botcore.views", level="INFO"):
            with self.captureOnCommitCallbacks(execute=True):
                renamed = self.client.patch(url, {"name": "Renamed"}, format="json")
                invalid = self.client.patch(url, {"enabled": "invalid"}, format="json")
            self.assertEqual(renamed.status_code, 200)
            self.assertEqual(invalid.status_code, 400)

    def test_update_without_enabled_does_not_restore_a_stale_enabled_value(self):
        stale_bot = TelegramBot.objects.create(name="Original bot")
        edit = TelegramBotSerializer(stale_bot, data={"name": "Renamed bot"}, partial=True)
        self.assertTrue(edit.is_valid(), edit.errors)

        response = self.client.patch(f"/api/bots/{stale_bot.pk}/", {"enabled": True}, format="json")
        self.assertEqual(response.status_code, 200)
        updated = edit.save()

        self.assertEqual(updated.name, "Renamed bot")
        self.assertTrue(updated.enabled)

    def test_bot_button_visibility_defaults_and_updates_independently(self):
        created = self.client.post("/api/bots/", {"name": "显示设置机器人"}, format="json")
        self.assertEqual(created.status_code, 201)
        self.assertIs(created.data["reply_keyboard_visible"], True)
        self.assertIs(created.data["inline_buttons_visible"], True)
        path = f"/api/bots/{created.data['id']}/"

        keyboard_hidden = self.client.patch(path, {"reply_keyboard_visible": False}, format="json")
        self.assertEqual(keyboard_hidden.status_code, 200)
        self.assertIs(keyboard_hidden.data["reply_keyboard_visible"], False)
        self.assertIs(keyboard_hidden.data["inline_buttons_visible"], True)

        inline_hidden = self.client.patch(path, {"inline_buttons_visible": False}, format="json")
        self.assertEqual(inline_hidden.status_code, 200)
        self.assertIs(inline_hidden.data["reply_keyboard_visible"], False)
        self.assertIs(inline_hidden.data["inline_buttons_visible"], False)

        invalid = self.client.patch(
            path, {"reply_keyboard_visible": True, "inline_buttons_visible": None}, format="json",
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("inline_buttons_visible", invalid.data)
        saved = self.client.get(path)
        self.assertEqual(saved.status_code, 200)
        self.assertIs(saved.data["reply_keyboard_visible"], False)
        self.assertIs(saved.data["inline_buttons_visible"], False)

    def test_stale_visibility_update_preserves_other_switch(self):
        bot = TelegramBot.objects.create(name="显示设置机器人")
        edit = TelegramBotSerializer(bot, data={"inline_buttons_visible": False}, partial=True)
        self.assertTrue(edit.is_valid(), edit.errors)

        response = self.client.patch(f"/api/bots/{bot.pk}/", {"reply_keyboard_visible": False}, format="json")
        self.assertEqual(response.status_code, 200)
        updated = edit.save()

        self.assertFalse(updated.inline_buttons_visible)
        self.assertFalse(updated.reply_keyboard_visible)

    def test_bot_token_can_be_created_replaced_and_cleared_without_exposing_it(self):
        initial_token = "1:fake-initial-token-for-local-tests"
        replacement_token = "1:fake-replacement-token-for-tests"
        created = self.client.post("/api/bots/", {
            "name": "Stored token bot",
            "token": initial_token,
        }, format="json")

        self.assertEqual(created.status_code, 201)
        self.assertTrue(created.data["credential_configured"])
        self.assertEqual(created.data["credential_source"], "stored")
        self.assertIsNone(created.data["token_env_var"])
        bot = TelegramBot.objects.get(pk=created.data["id"])
        detail_url = f"/api/bots/{bot.pk}/"
        initial_ciphertext = bot.token_ciphertext
        self.assertNotEqual(initial_ciphertext, initial_token)
        self.assertEqual(decrypt_text(initial_ciphertext), initial_token)
        detail = self.client.get(detail_url)
        listed = self.client.get("/api/bots/")
        for response, status_code in ((created, 201), (detail, 200), (listed, 200)):
            self.assertNotContains(response, initial_token, status_code=status_code)
            self.assertNotContains(response, initial_ciphertext, status_code=status_code)
            self.assertNotContains(response, '"token"', status_code=status_code)
            self.assertNotContains(response, '"token_ciphertext"', status_code=status_code)

        omitted = self.client.patch(detail_url, {"name": "Renamed"}, format="json")
        self.assertEqual(omitted.status_code, 200)
        bot.refresh_from_db()
        self.assertEqual(bot.token_ciphertext, initial_ciphertext)

        invalid = self.client.patch(detail_url, {"token": "not-a-token"}, format="json")
        self.assertEqual(invalid.status_code, 400)
        self.assertNotContains(invalid, "not-a-token", status_code=400)
        bot.refresh_from_db()
        self.assertEqual(bot.token_ciphertext, initial_ciphertext)

        replaced = self.client.patch(detail_url, {"token": f"  {replacement_token}  "}, format="json")
        self.assertEqual(replaced.status_code, 200)
        self.assertTrue(replaced.data["credential_configured"])
        self.assertEqual(replaced.data["credential_source"], "stored")
        self.assertNotContains(replaced, replacement_token)
        bot.refresh_from_db()
        self.assertEqual(decrypt_text(bot.token_ciphertext), replacement_token)

        cleared = self.client.patch(detail_url, {"token": ""}, format="json")
        self.assertEqual(cleared.status_code, 200)
        self.assertFalse(cleared.data["credential_configured"])
        self.assertIsNone(cleared.data["credential_source"])
        bot.refresh_from_db()
        self.assertEqual(bot.token_ciphertext, "")

    def test_multiple_bots_can_be_created_without_token_environment_variables(self):
        for index in (1, 2):
            response = self.client.post("/api/bots/", {
                "name": f"Bot {index}",
                "token": f"{index}:fake-token-for-local-tests-only",
            }, format="json")
            self.assertEqual(response.status_code, 201)
            self.assertIsNone(response.data["token_env_var"])
            self.assertEqual(response.data["credential_source"], "stored")

    def test_bot_api_does_not_render_submitted_token_in_an_html_form(self):
        submitted_token = "1:fake-browser-token-for-local-tests"
        response = self.client.post("/api/bots/", {"token": submitted_token}, HTTP_ACCEPT="text/html")
        self.assertNotContains(response, submitted_token, status_code=406)

    @patch.dict(os.environ, {"LEGACY_BOT_TOKEN": "fake-legacy-token"}, clear=False)
    def test_bot_token_preserves_legacy_fallback_and_fails_closed_if_unreadable(self):
        bot = TelegramBot.objects.create(name="Legacy bot", token_env_var="LEGACY_BOT_TOKEN")
        detail_url = f"/api/bots/{bot.pk}/"
        legacy = self.client.get(detail_url)
        self.assertTrue(legacy.data["credential_configured"])
        self.assertEqual(legacy.data["credential_source"], "environment")
        self.assertNotContains(legacy, "fake-legacy-token")

        saved = self.client.patch(detail_url, {"token": "1:fake-legacy-replacement-token"}, format="json")
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(saved.data["credential_configured"])
        self.assertEqual(saved.data["credential_source"], "stored")

        with self.settings(CONFIG_ENCRYPTION_KEY="different-local-test-key"):
            unreadable = self.client.get(detail_url)
            self.assertFalse(unreadable.data["credential_configured"])
            self.assertEqual(unreadable.data["credential_source"], "stored")

        cleared = self.client.patch(detail_url, {"token": ""}, format="json")
        self.assertEqual(cleared.status_code, 200)
        self.assertTrue(cleared.data["credential_configured"])
        self.assertEqual(cleared.data["credential_source"], "environment")

    def test_bot_clone_copies_safe_configuration_and_buttons(self):
        source = TelegramBot.objects.create(
            name="Main",
            token_env_var="MAIN_BOT_TOKEN",
            token_ciphertext=encrypt_text("1:fake-clone-source-token-for-tests"),
            enabled=True,
            welcome_enabled=False,
            welcome_message="Hello {first_name}",
            reply_keyboard_visible=False,
            inline_buttons_visible=False,
        )
        TelegramBot.objects.get(pk=source.pk).buttons.create(
            text="Help", url="https://example.com/help", row=1, position=1,
        )

        response = self.client.post(
            f"/api/bots/{source.pk}/clone/",
            {"billing_plan": "pro"},
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        clone = TelegramBot.objects.get(pk=response.data["id"])
        self.assertEqual(clone.cloned_from_id, source.pk)
        self.assertEqual(clone.welcome_message, source.welcome_message)
        self.assertFalse(clone.reply_keyboard_visible)
        self.assertFalse(clone.inline_buttons_visible)
        self.assertIs(response.data["reply_keyboard_visible"], False)
        self.assertIs(response.data["inline_buttons_visible"], False)
        self.assertFalse(clone.enabled)
        self.assertIsNone(clone.telegram_id)
        self.assertNotEqual(clone.token_env_var, source.token_env_var)
        self.assertEqual(clone.token_ciphertext, "")
        self.assertNotIn("token", response.data)
        self.assertNotContains(response, source.token_ciphertext, status_code=201)
        self.assertEqual(clone.buttons.count(), 1)
        self.assertEqual(response.data["billing"]["status"], "reserved")
        self.assertEqual(response.data["billing"]["plan"], "pro")

    def test_bot_clone_respects_clone_enabled(self):
        source = TelegramBot.objects.create(
            name="Private", token_env_var="PRIVATE_BOT_TOKEN", clone_enabled=False,
        )
        count_before = TelegramBot.objects.count()
        response = self.client.post(f"/api/bots/{source.pk}/clone/", {}, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(TelegramBot.objects.count(), count_before)
