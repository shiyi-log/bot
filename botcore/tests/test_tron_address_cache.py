import os
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.core.cache import caches
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone
from redis.exceptions import ConnectionError

from botcore.models import TelegramBot, TelegramUser, TronAddress, TronSubscription
from botcore.runtime_logging.django import ExceptionReporterFilter
from botcore.tron.address_cache import MONITORED_ADDRESSES_KEY, refresh_monitored_addresses
from botcore.tron.addresses import hex_to_address


@override_settings(CACHES={
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    "tron_addresses": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "test-tron-addresses",
        "TIMEOUT": 60,
    },
})
class TronAddressCacheTests(TestCase):
    def setUp(self):
        self.cache = caches["tron_addresses"]
        self.cache.clear()
        self.addCleanup(self.cache.clear)

    def test_warmup_uses_enabled_managed_and_subscribed_addresses(self):
        bot = TelegramBot.objects.create(name="监控机器人")
        user = TelegramUser.objects.create(telegram_id=123)
        managed = TronAddress.objects.create(address=hex_to_address(f"41{1:040x}"), balance_sun=100)
        subscribed = TronAddress.objects.create(address=hex_to_address(f"41{2:040x}"), admin_managed=False)
        paused = TronAddress.objects.create(address=hex_to_address(f"41{3:040x}"), admin_managed=False)
        disabled = TronAddress.objects.create(address=hex_to_address(f"41{4:040x}"), enabled=False)
        for address, started_at in ((subscribed, timezone.now()), (paused, None), (disabled, timezone.now())):
            TronSubscription.objects.create(
                bot=bot, user=user, telegram_bot_id=456, address=address, resource_started_at=started_at,
            )

        with patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "0"}):
            output = StringIO()
            call_command("warm_tron_address_cache", stdout=output)
        self.assertEqual(self.cache.get(MONITORED_ADDRESSES_KEY), sorted([managed.address, subscribed.address]))
        self.assertIn("信息 [TRON] TRON 监控地址已写入 Redis。 监控地址数=2", output.getvalue())

        TronAddress.objects.update(enabled=False)
        call_command("warm_tron_address_cache", stdout=StringIO())
        self.assertEqual(self.cache.get(MONITORED_ADDRESSES_KEY), [])

    def test_refresh_rebuilds_missing_key_and_keeps_a_present_snapshot(self):
        first = TronAddress.objects.create(address=hex_to_address(f"41{1:040x}"))
        refresh_monitored_addresses()
        self.assertEqual(self.cache.get(MONITORED_ADDRESSES_KEY), [first.address])

        second = TronAddress.objects.create(address=hex_to_address(f"41{2:040x}"))
        with self.assertNumQueries(0):
            refresh_monitored_addresses()
        self.assertEqual(self.cache.get(MONITORED_ADDRESSES_KEY), [first.address])

        self.cache.delete(MONITORED_ADDRESSES_KEY)
        refresh_monitored_addresses()
        self.assertEqual(self.cache.get(MONITORED_ADDRESSES_KEY), sorted([first.address, second.address]))

    def test_redis_failures_are_redacted_and_refresh_can_recover(self):
        error = ConnectionError("redis://synthetic-secret@example.test")
        with patch.object(self.cache, "set", side_effect=error):
            with self.assertRaisesMessage(CommandError, "错误类型=连接失败") as raised:
                call_command("warm_tron_address_cache", stdout=StringIO())
        self.assertNotIn("synthetic-secret", str(raised.exception))

        with (
            patch.object(self.cache, "has_key", side_effect=error),
            self.assertLogs("botcore.tron.address_cache", level="WARNING") as logs,
        ):
            refresh_monitored_addresses()
            refresh_monitored_addresses()
        self.assertEqual(len(logs.output), 1)
        self.assertIn("error_type=ConnectionError", logs.output[0])
        self.assertIn("扫块继续从数据库读取监控地址配置。", logs.output[0])
        self.assertNotIn("synthetic-secret", logs.output[0])

        refresh_monitored_addresses()
        self.assertEqual(self.cache.get(MONITORED_ADDRESSES_KEY), [])

    def test_debug_settings_hide_address_cache_location(self):
        with override_settings(CACHES={**settings.CACHES, "tron_addresses": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": ["redis://synthetic-secret@example.test"],
        }}):
            filter_ = ExceptionReporterFilter()
            safe_caches = filter_.get_safe_settings()["CACHES"]
            self.assertEqual(safe_caches["tron_addresses"]["LOCATION"], filter_.cleansed_substitute)
