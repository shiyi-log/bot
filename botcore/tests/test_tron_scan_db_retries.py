import os
from contextlib import contextmanager
from io import StringIO
from unittest.mock import Mock, call, patch

from django.core.management import call_command
from django.db import OperationalError, connections
from django.test import TransactionTestCase

from botcore.management.commands import scan_tron_blocks
from botcore.tests.test_tron_notification_events import native_transfer
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.providers import TronBlockProvider, TronRateLimited
from botcore.tron.subscriptions import eligible_addresses


class ScannerConnectionTests(TransactionTestCase):
    @patch.dict(os.environ, {"ENABLE_TRON_NETWORK": "1", "BOT_RUNTIME_LOG_FORMAT": "structured"})
    def test_local_retry_discards_broken_connections_and_rechecks_backlog(self):
        store = MemoryTronStore()
        provider = Mock(spec=TronBlockProvider)
        provider.get_latest_block_number.side_effect = [100, 101, TronRateLimited(42), 250, KeyboardInterrupt]
        provider.get_block.return_value = {"transactions": [native_transfer()]}
        attempts = 0
        broken = False

        def recycle():
            nonlocal broken
            broken = False

        def configure(*, previous=None):
            nonlocal attempts, broken
            attempts += 1
            self.assertIs(previous, provider if attempts == 3 else None)
            # 首次读取配置和第二个区块读取地址时各断连一次，未回收时重试仍会失败。
            if attempts == 1 or broken:
                broken = True
                raise OperationalError("synthetic broken connection")
            return provider, None

        def addresses():
            nonlocal broken
            if provider.get_block.call_count == 2:
                broken = True
                raise OperationalError("synthetic broken connection")
            return eligible_addresses()

        wait = Mock(side_effect=[False, False, False, KeyboardInterrupt])

        @contextmanager
        def lock(worker, stop_event, on_wait):
            with patch.object(stop_event, "wait", wait):
                yield True

        stderr = StringIO()
        with (
            patch.object(connections["default"], "close_if_unusable_or_obsolete", side_effect=recycle),
            patch.object(scan_tron_blocks, "configure_tron_provider", side_effect=configure),
            patch.object(scan_tron_blocks, "get_tron_store", return_value=store),
            patch.object(scan_tron_blocks, "local_database_process_lock", new=lock),
            patch("botcore.tron.scanner.eligible_addresses", side_effect=addresses),
            self.assertRaises(KeyboardInterrupt),
        ):
            call_command("scan_tron_blocks", "--local-launcher", stdout=StringIO(), stderr=stderr)

        self.assertEqual(wait.call_args_list, [call(15), call(15), call(42)])
        self.assertEqual(attempts, 3)
        self.assertEqual(provider.get_block.call_args_list, [call(100), call(101), call(250)])
        self.assertEqual(store.get("cursor", "mainnet")["next_block"], 251)
        self.assertIn("first_skipped_block=101 last_skipped_block=249 skipped=149", stderr.getvalue())
        self.assertNotIn("synthetic broken connection", stderr.getvalue())
