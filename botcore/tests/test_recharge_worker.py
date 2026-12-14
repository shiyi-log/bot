"""验证固化补扫的调度、故障隔离和常驻进程退出。"""

from io import StringIO
from threading import Event, current_thread
from unittest.mock import Mock, call, patch

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TransactionTestCase

from botcore.management.commands.scan_tron_blocks import Command
from botcore.management.recharge_worker import RechargeWorker
from botcore.tests.test_auto_recharge import RechargeFixture, TX_ID
from botcore.tests.test_tron_notification_events import native_transfer
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.models import ShopLedgerEntry, ShopRechargeNotification
from botcore.tron.scan_cursor import load_scan_cursor

WORKER = "botcore.management.recharge_worker"
COMMAND = "botcore.management.commands.scan_tron_blocks"


class WorkerLifecycleTests(SimpleTestCase):
    def test_standalone_scanner_keeps_worker_on_retry_and_replaces_it_on_config_change(self):
        first, second = Mock(), Mock()
        store = MemoryTronStore()
        with (
            patch(f"{COMMAND}.configure_tron_provider", side_effect=[(first, None), (first, None), (second, None)]),
            patch(f"{COMMAND}.get_tron_store", return_value=store),
            patch(f"{COMMAND}.scan_blocks", side_effect=[OSError(), OSError(), KeyboardInterrupt]),
            patch(f"{COMMAND}.Command._event"),
            patch(f"{COMMAND}.refresh_monitored_addresses"),
            patch(f"{COMMAND}.time.sleep") as sleep,
            patch(f"{COMMAND}.RechargeWorker") as worker,
            self.assertRaises(KeyboardInterrupt),
        ):
            call_command("scan_tron_blocks", stdout=StringIO(), stderr=StringIO())
        self.assertEqual(sleep.call_args_list, [call(15), call(15)])
        self.assertEqual(worker.return_value.method_calls, [
            call.start(first, store), call.start(second, store), call.close(),
        ])

    def test_sweep_error_does_not_prevent_ready_payment_or_expose_node_error(self):
        event = Mock()
        worker = RechargeWorker(event)
        with (
            patch(f"{WORKER}.sweep_recharge_blocks", side_effect=TimeoutError("synthetic")),
            patch(f"{WORKER}.process_recharge_checks", return_value={"credited": 1, "failed": 0}) as checks,
            patch(f"{WORKER}.expire_recharge_orders") as expire,
        ):
            self.assertFalse(worker.tick(Mock(), Mock()))
            self.assertFalse(worker.tick(Mock(), Mock()))
            with self.assertRaisesRegex(CommandError, "补扫失败"):
                worker.tick(Mock(), Mock(), once=True)
            self.assertEqual(checks.call_count, 3)
            expire.assert_called_once()
        self.assertEqual(sum(c.args[0] == "WARNING" for c in event.call_args_list), 1)
        self.assertNotIn("synthetic", str(event.call_args_list))

    def test_shutdown_interrupts_wait_and_closes_thread_connections(self):
        active = Event()
        worker = RechargeWorker(Mock())
        with (
            patch(f"{WORKER}.close_old_connections"),
            patch(f"{WORKER}.connections") as database,
            patch.object(worker, "tick", side_effect=lambda *_: active.set()),
        ):
            worker.start(Mock(), Mock())
            thread = worker.thread
            try:
                self.assertTrue(active.wait(timeout=3))
            finally:
                worker.close()
            self.assertFalse(thread.is_alive())
            database.close_all.assert_called_once()


class BackloggedScannerTests(RechargeFixture, TransactionTestCase):
    def test_automatic_credit_while_regular_scanner_is_still_behind(self):
        self._check_credit_with_blocked_scan()

    def test_fast_regular_failures_do_not_cancel_slow_solid_checks(self):
        self._check_credit_with_blocked_scan(failures=3)

    def _check_credit_with_blocked_scan(self, failures=0):
        order = self.create()
        event = self.receipt(order)
        stamp = int(event.block_timestamp.timestamp() * 1000)
        transfer = {**native_transfer(amount=order.expected_amount_sun), "txID": TX_ID}
        provider = Mock()
        store = MemoryTronStore()
        load_scan_cursor(store, 4)
        credited = Event()
        fetching = Event()
        resume = Event()
        stop = Event()
        workers = set()
        attempts = 0

        def solid_block(height, *, deadline):
            workers.add(current_thread())
            if height is None and failures:
                fetching.set()
                if not resume.wait(timeout=3):
                    raise TimeoutError
            number = 500 if height is None else height
            return {
                "block_header": {"raw_data": {"number": number, "timestamp": stamp - 3000 * (500 - number)}},
                "transactions": [transfer] if number == 500 else [],
            }

        def observe(level, name, message, **fields):
            if name == "tron.recharge_checked" and fields.get("credited") == 1:
                credited.set()

        def scan(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts <= failures:
                self.assertTrue(fetching.wait(timeout=3))
                raise OSError("普通节点暂时不可用")
            self.assertTrue(credited.wait(timeout=8))
            raise KeyboardInterrupt

        def retry(seconds):
            if attempts > failures:
                raise KeyboardInterrupt
            if attempts == failures:
                resume.set()

        provider.get_solid_block.side_effect = solid_block
        provider.get_confirmed_transaction.return_value = transfer
        provider.get_confirmed_transaction_receipt.return_value = {
            "id": TX_ID, "blockNumber": 500, "blockTimeStamp": stamp, "receipt": {"net_usage": 267},
        }
        with (
            patch(f"{COMMAND}.configure_tron_provider", return_value=(provider, None)),
            patch(f"{COMMAND}.get_tron_store", return_value=store),
            patch(f"{COMMAND}.scan_blocks", side_effect=scan),
            patch(f"{COMMAND}.Command._event", side_effect=observe),
            patch(f"{COMMAND}.refresh_monitored_addresses"),
            patch.object(stop, "wait", side_effect=retry),
            self.assertRaises(KeyboardInterrupt),
        ):
            if failures:
                command = Command(stdout=StringIO(), stderr=StringIO())
                command._run({"once": False, "confirmations": 0, "verbosity": 1}, stop_event=stop)
            else:
                call_command("scan_tron_blocks", stdout=StringIO(), stderr=StringIO())
        self.assertEqual(attempts, failures + 1)
        # 一次付款窗口需要多轮取块，普通节点连续失败不应中断任何一轮。
        self.assertEqual(len(workers), 1)
        self.assertTrue(credited.is_set())
        self.assertEqual(store.get("cursor", "mainnet")["next_block"], 4)
        self.assertEqual(store.get("cursor", "shop_solid")["next_block"], 501)
        self.assertEqual(ShopLedgerEntry.objects.get().amount_sun, order.expected_amount_sun)
        self.assertEqual(ShopRechargeNotification.objects.get().recharge_id, order.pk)
