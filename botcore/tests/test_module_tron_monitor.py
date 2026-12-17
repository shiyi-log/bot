"""检查模块停用时资源监控的暂停、重启和地址间中断。"""

import os
import threading
from io import StringIO
from unittest.mock import call, patch

from django.core.management import CommandError, call_command
from django.test import TestCase

from botcore.models import BotSettings, ModuleSwitch, TronAddress
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.providers import DEFAULT_USDT_CONTRACT, TronGridProvider, TronSnapshot


@patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "1", "BOT_DEPLOY_ROOT": "/managed"})
class MonitorModuleTests(TestCase):
    def setUp(self):
        BotSettings.objects.create(tron_monitor_enabled=True, tron_api_key="synthetic", tron_poll_interval=60)
        self.address = TronAddress.objects.create(address=DEFAULT_USDT_CONTRACT)
        self.store = self.enterContext(patch("botcore.tron.monitoring.get_tron_store", return_value=MemoryTronStore()))
        self.fetch = self.enterContext(patch.object(TronGridProvider, "get_snapshot", return_value=TronSnapshot(0)))

    def test_disabled_module_rejects_single_pass_before_storage_or_network(self):
        ModuleSwitch.objects.create(key="tron", enabled=False)
        with self.assertRaisesMessage(CommandError, "TRON 模块已关闭"):
            call_command("monitor_tron", "--once", stdout=StringIO(), stderr=StringIO())
        self.fetch.assert_not_called()
        self.store.assert_not_called()
        self.address.refresh_from_db()
        self.assertIsNone(self.address.last_checked_at)

    def test_continuous_monitor_pauses_between_addresses_and_resumes_with_unchecked_first(self):
        second = TronAddress.objects.create(address="T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb")
        switch = ModuleSwitch.objects.create(key="tron", enabled=False)

        def fetch(address):
            if self.fetch.call_count == 1:
                ModuleSwitch.objects.filter(pk=switch.pk).update(enabled=False)
            return TronSnapshot(balance_sun=1)

        def wait(seconds):
            if seconds == 60:
                raise KeyboardInterrupt
            self.assertEqual(seconds, 3)
            self.assertLessEqual(self.fetch.call_count, 1)
            if self.fetch.called:
                second.refresh_from_db()
                self.assertIsNone(second.last_checked_at)
            else:
                self.store.assert_not_called()
            ModuleSwitch.objects.filter(pk=switch.pk).update(enabled=True)

        self.fetch.side_effect = fetch
        with patch.object(threading.Event, "wait", side_effect=wait) as sleep:
            call_command("monitor_tron", stdout=StringIO(), stderr=StringIO())
        self.assertEqual(sleep.call_args_list, [call(3), call(3), call(60)])
        self.assertEqual(self.fetch.call_args_list, [
            call(self.address.address), call(second.address), call(self.address.address),
        ])
        self.assertEqual(TronAddress.objects.filter(balance_sun=1).count(), 2)
