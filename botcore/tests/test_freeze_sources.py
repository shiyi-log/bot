"""离线覆盖两种来源、账户余额及跨渠道投递的完整路径。"""

import os
import threading
from datetime import timedelta
from io import StringIO
from unittest.mock import Mock, patch

from django.core.management import call_command, CommandError
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from botcore.bot.bark_monitoring import deliver_monitor_batch
from botcore.bot.freeze_groups import FreezeGroupDelivery
from botcore.bot.transport import TelegramBotIdentity
from botcore.bot.tron_notification_delivery import TronNotificationDelivery
from botcore.crypto import encrypt_text
from botcore.models import (
    BarkBinding, ModuleSwitch, TelegramBot, TelegramBotGroup, TelegramGroup, TelegramLoginAccount, TelegramUser,
    TronAddress, TronFreezeBroadcast, TronFreezeSettings, TronSubscription,
)
from botcore.tests.test_freeze_pending import GENESIS, MEMBER, pending
from botcore.tests.test_tron_notification_events import FakeTransferBlockProvider
from botcore.tests.test_tron_usdt_freeze import (
    CONFIRM, EXECUTED, FROZEN, SUBMITTED, TARGET, TIME, TX_ID, receipt, submit, transaction, value,
)
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address
from botcore.tron.contracts import DEFAULT_USDT_CONTRACT
from botcore.tron.freeze_config import PENDING, SENTINEL_RESULT, SENTINEL_WARNING, pending_url
from botcore.tron.freeze_sentinel import SentinelUnavailable
from botcore.tron.freeze_sources import FreezeSource
from botcore.tron.providers import TronGridProvider
from botcore.tron.redis_store import TronRedisUnavailable
from botcore.tron.scanner import scan_blocks


class SourceTests(TestCase):
    def setUp(self):
        self.now = TIME - timedelta(minutes=1)
        self.enterContext(patch("django.utils.timezone.now", side_effect=lambda: self.now))
        self.enterContext(patch.dict(
            os.environ, ENABLE_TELEGRAM_ACCOUNT_NETWORK="1", ENABLE_TRON_NETWORK="1",
            TRON_PENDING_API_URL="https://fullnode.example.test",
            TRON_PENDING_API_ALLOWED_HOSTS="fullnode.example.test", ENABLE_BARK_NETWORK="1",
        ))
        self.store = MemoryTronStore()
        self.storage = self.enterContext(patch("botcore.tron.freeze_sources.get_tron_store", return_value=self.store))
        self.reader = TelegramLoginAccount.objects.create(
            status="logged_in", telegram_id=301, phone="+12025550199", session_string="offline",
        )
        self.config = TronFreezeSettings.objects.create(
            pending_enabled=True, pending_since=self.now, sentinel_account=self.reader,
            sentinel_telegram_id=301, sentinel_since=self.now,
        )
        self.address = TronAddress.objects.create(address=hex_to_address(TARGET))
        self.bot = TelegramBot.objects.create(
            name="离线", enabled=True, telegram_id=101, token_ciphertext=encrypt_text("101:offline"),
        )
        owner = TelegramUser.objects.create(telegram_id=201)
        TronSubscription.objects.create(
            bot=self.bot, user=owner, telegram_bot_id=101, address=self.address,
            transfer_started_at=self.now, remark="本人备注",
        )
        BarkBinding.objects.create(
            bot=self.bot, telegram_bot_id=101, user=owner, device_key="fake-device", enabled_since=self.now,
        )
        group = TelegramGroup.objects.create(telegram_id=-1000000000001, group_type="supergroup")
        link = TelegramBotGroup.objects.create(bot=self.bot, group=group, group_type="supergroup")
        TronFreezeBroadcast.objects.create(
            address=self.address, bot_group=link, chat_id=group.telegram_id,
            telegram_bot_id=101, address_value=self.address.address,
        )
        self.now = TIME
        self.transport = Mock()
        self.transport.get_me.return_value = TelegramBotIdentity(101, "离线", None)
        self.sender = Mock()
        self.sentinel = self.enterContext(patch("botcore.tron.freeze_sources.poll_sentinel"))
        self.balance = Mock()
        self.balance.get_freeze_balances.return_value = {"USDT": 12345678, "TRX": 0}
        self.enterContext(patch("botcore.tron.freeze_sources.configure_tron_provider", return_value=(self.balance, None)))
        self.pending = self.enterContext(patch("botcore.tron.freeze_pending.PendingProvider._request_json"))
        self.stream = FreezeSource(SENTINEL_WARNING)
        self.pool = FreezeSource(PENDING)

    def signal(self, pk, kind=SENTINEL_WARNING):
        return {
            "alert_type": kind, "address_value": self.address.address, "message_id": pk,
            "observed_at": self.now, "expires_at": self.now + timedelta(minutes=5),
        }

    def deliver(self, expected="sent", count=1):
        for worker in (TronNotificationDelivery, FreezeGroupDelivery):
            result = worker(lambda _: self.transport, store=self.store).deliver_batch(stopping=lambda: False)
            self.assertEqual(result[expected], count)
        result = deliver_monitor_batch(store=self.store, stopping=lambda: False, send=self.sender)
        self.assertEqual(result[expected], count)

    def chain(self, tx_id, *, executed=False, height=7):
        data = CONFIRM if executed else submit()
        proof = receipt(FROZEN, EXECUTED) if executed else receipt(SUBMITTED)
        provider = FakeTransferBlockProvider(transaction(value(data), tx_id=tx_id), TIME, height=height)
        provider.get_transaction_receipt = Mock(return_value={**proof, "id": tx_id, "blockNumber": height})
        provider.get_freeze_balances = self.balance.get_freeze_balances
        return scan_blocks(provider, store=self.store)

    @override_settings(TRON_REDIS_URL="redis://fake.test/0")
    def test_baseline_restart_empty_page_replay_and_telegram_bark_and_group(self):
        self.sentinel.side_effect = [(10, []), (11, []), (12, [self.signal(12)]), (12, [self.signal(12)])]
        self.assertEqual(self.stream.poll(), (0, 0))
        self.assertEqual(FreezeSource(SENTINEL_WARNING).poll(), (0, 0))
        self.assertEqual(self.stream.poll(), (1, 2))
        self.assertEqual(self.stream.poll(), (0, 0))
        self.assertEqual([c.args[1] for c in self.sentinel.call_args_list], [None, 10, 11, 12])
        self.assertEqual(self.store.get("freeze_source_cursor", "sentinel")["message_id"], 12)
        self.balance.get_freeze_balances.assert_called_once()
        self.assertFalse(self.store.records("cursor"))
        self.assertFalse(self.store.records("freeze_proposals"))
        with patch("botcore.api.tron.views.get_tron_store", return_value=self.store):
            response = APIClient().get("/api/tron/alerts/", {"alert_type": SENTINEL_WARNING})
            self.assertEqual(response.status_code, 200)
            row, = response.json()["results"]
            self.assertIsNone(row["block_timestamp"])
            self.assertEqual(row["tx_id"], "")
            self.assertEqual(row["current_value"]["balances"]["usdt_sun"], "12345678")
        self.deliver()
        private, group = self.transport.send_message.call_args_list
        bark = self.sender.call_args.kwargs
        self.assertIn("本人备注", private.args[1])
        self.assertNotIn("本人备注", group.args[1] + bark["body"])
        for text in (str(private), str(group), str(bark)):
            self.assertIn("https://t.me/TRONSentinel/12", text)
            self.assertIn("第三方", text)
            self.assertIn("12.345678 USDT", text)
            self.assertIn("0.00 TRX", text)

    def test_cursor_and_notices_rollback_and_competing_poll_cannot_rewind(self):
        self.sentinel.return_value = (10, [])
        self.stream.poll()
        self.sentinel.return_value = (11, [self.signal(11)])
        with patch.object(self.store, "_commit", side_effect=TronRedisUnavailable()), self.assertRaises(TronRedisUnavailable):
            self.stream.poll()
        self.assertFalse(self.store.records("alerts"))
        self.assertEqual(self.store.get("freeze_source_cursor", "sentinel")["message_id"], 10)
        self.assertEqual(self.stream.poll(), (1, 2))

        def concurrent(*args):
            row = self.store.get("freeze_source_cursor", "sentinel")
            self.store.atomic(lambda txn: txn.put("freeze_source_cursor", "sentinel", {**row, "message_id": 17}))
            return 14, [self.signal(14, SENTINEL_RESULT)]

        self.sentinel.side_effect = concurrent
        self.assertEqual(self.stream.poll(), (0, 0))
        self.assertEqual(self.store.get("freeze_source_cursor", "sentinel")["message_id"], 17)

    def test_claimed_result_is_separate_from_onchain_and_becomes_stale(self):
        self.sentinel.side_effect = [(10, []), (12, [self.signal(11), self.signal(12, SENTINEL_RESULT)])]
        self.stream.poll()
        self.assertEqual(self.stream.poll(), (2, 2))
        self.assertEqual(self.store.get("alerts", 1)["superseded_by"], 2)
        self.assertFalse(self.store.records("freeze_proposals"))
        self.assertEqual(self.chain(TX_ID, executed=True)["notifications"], 2)
        self.assertEqual(self.store.get("alerts", 2)["superseded_by"], 3)
        self.deliver()
        self.assertEqual(self.transport.send_message.call_count, 2)
        self.assertIn("冻结已执行", self.transport.send_message.call_args.args[1])

    def test_pending_replay_promoted_by_exact_submission_only(self):
        tx = pending()
        ids = {"txId": [tx["txID"]]}
        self.pending.side_effect = [GENESIS, ids, tx, MEMBER, ids, tx, MEMBER]
        self.assertEqual(self.pool.poll(), (1, 2))
        self.assertEqual(self.pool.poll(), (0, 0))
        self.balance.get_freeze_balances.assert_called_once()
        self.assertEqual(self.chain(tx["txID"])["notifications"], 2)
        self.assertEqual(self.store.get("alerts", 1)["superseded_by"], 2)
        self.deliver()
        self.assertIn("冻结预警", self.transport.send_message.call_args.args[1])
        self.assertEqual(self.transport.send_message.call_count, 2)
        self.assertEqual(self.sender.call_count, 1)
        self.assertFalse(self.store.records("events"))

    def test_unrelated_execution_does_not_cancel_another_pending_transaction(self):
        first, second = pending(), pending(seed=2)
        self.pending.side_effect = [GENESIS, {"txId": [first["txID"]]}, first, MEMBER,
                                    {"txId": [second["txID"]]}, second, MEMBER]
        self.assertEqual(self.pool.poll(), (1, 2))
        self.chain(TX_ID, executed=True)
        self.assertEqual(self.pool.poll(), (1, 2))
        self.deliver(count=3)
        self.assertEqual(self.transport.send_message.call_count, 6)
        self.assertIn("待打包", self.transport.send_message.call_args.args[1])

    def test_late_pool_message_and_disabled_sources(self):
        tx = pending()
        self.chain(tx["txID"])
        self.pending.side_effect = [GENESIS, {"txId": [tx["txID"]]}, tx, MEMBER]
        self.assertEqual(self.pool.poll(), (0, 0))
        self.sentinel.side_effect = [(10, []), (11, [self.signal(11, SENTINEL_RESULT)])]
        self.stream.poll()
        self.stream.poll()
        TronFreezeSettings.objects.update(sentinel_account=None)
        self.deliver()
        self.assertEqual(self.sender.call_count, 1)
        self.assertIn("多签", self.sender.call_args.kwargs["body"])

    def test_balance_errors_and_expired_source(self):
        self.balance.get_freeze_balances.side_effect = TimeoutError()
        self.sentinel.side_effect = [(10, []), (11, [self.signal(11)]), (12, [self.signal(12, SENTINEL_RESULT)])]
        self.stream.poll()
        self.stream.poll()
        self.deliver()
        self.assertIn("余额：暂不可用", self.transport.send_message.call_args.args[1])
        self.stream.poll()
        self.now += timedelta(minutes=5)
        self.deliver("cancelled")

    def test_network_switch_and_account_replacement(self):
        with patch.dict(os.environ, ENABLE_TRON_NETWORK="0", ENABLE_TELEGRAM_ACCOUNT_NETWORK="0"):
            with self.assertRaises(CommandError) as error:
                call_command("monitor_freeze_sources", "--once")
            self.assertEqual(error.exception.returncode, 78)
            call_command("monitor_freeze_sources", "--local-launcher")
        TelegramLoginAccount.objects.update(telegram_id=302)
        self.stream.poll()
        TronFreezeSettings.objects.update(pending_enabled=False)
        self.pool.poll()
        self.sentinel.assert_not_called()
        self.pending.assert_not_called()
        self.storage.assert_not_called()

    def test_paused_modules_skip_storage_and_external_reads(self):
        switch = ModuleSwitch.objects.create(key="tron", enabled=False)
        self.assertEqual(self.pool.poll(), (0, 0))
        self.assertEqual(self.stream.poll(), (0, 0))
        switch.delete()
        ModuleSwitch.objects.create(key="accounts", enabled=False)
        self.assertEqual(self.stream.poll(), (0, 0))
        self.storage.assert_not_called()
        self.sentinel.assert_not_called()
        self.pending.assert_not_called()
        self.pending.side_effect = [GENESIS, {"txId": []}]
        self.assertEqual(self.pool.poll(), (0, 0))
        self.assertEqual(self.pending.call_count, 2)

    def test_pause_while_reading_does_not_commit_cursor_or_lookup_balances(self):
        def pause(*args):
            ModuleSwitch.objects.create(key="accounts", enabled=False)
            return 11, [self.signal(11)]

        self.sentinel.side_effect = pause
        self.assertEqual(self.stream.poll(), (0, 0))
        self.assertIsNone(self.store.get("freeze_source_cursor", "sentinel"))
        self.balance.get_freeze_balances.assert_not_called()
        ModuleSwitch.objects.filter(key="accounts").delete()
        self.sentinel.side_effect = None
        self.sentinel.return_value = (12, [])
        self.assertEqual(self.stream.poll(), (0, 0))
        self.assertEqual(self.store.get("freeze_source_cursor", "sentinel")["message_id"], 12)

    def test_pending_requires_exact_https_host_before_accessing_storage_or_provider(self):
        for hosts in ("", "example.test", "*.example.test", "other.example.test"):
            with self.subTest(hosts=hosts), patch.dict(os.environ, TRON_PENDING_API_ALLOWED_HOSTS=hosts):
                self.assertEqual(pending_url(), "")
                self.assertEqual(self.pool.poll(), (0, 0))
        self.storage.assert_not_called()
        self.pending.assert_not_called()
        with patch.dict(os.environ, TRON_PENDING_API_ALLOWED_HOSTS="other.example.test, FULLNODE.EXAMPLE.TEST "):
            self.assertEqual(pending_url(), "https://fullnode.example.test")
            self.pending.side_effect = [GENESIS, {"txId": []}]
            self.assertEqual(self.pool.poll(), (0, 0))
        self.assertEqual(self.pending.call_count, 2)

    def test_pending_url_rejects_embedded_credentials_and_preserves_local_http(self):
        for url in (
            "http://fullnode.example.test", "https://x:y@fullnode.example.test",
            "https://fullnode.example.test?secret=x", "https://fullnode.example.test#fragment",
        ):
            with patch.dict(os.environ, TRON_PENDING_API_URL=url):
                self.assertFalse(pending_url())
        for url in ("http://localhost", "http://127.0.0.1", "http://10.0.0.1"):
            with patch.dict(os.environ, TRON_PENDING_API_URL=url, TRON_PENDING_API_ALLOWED_HOSTS=""):
                self.assertEqual(pending_url(), url)

    def test_once_runs_other_lane_on_failure_and_redacts(self):
        self.pending.side_effect = TimeoutError("secret-key")
        self.sentinel.return_value = (10, [])
        log = StringIO()
        with self.assertRaises(CommandError):
            call_command("monitor_freeze_sources", "--once", stdout=log, stderr=log)
        self.assertNotIn("secret-key", log.getvalue())
        self.assertEqual(self.store.get("freeze_source_cursor", "sentinel")["message_id"], 10)

    def test_continuous_sources_are_independent_and_respect_floodwait(self):
        gate = threading.Barrier(2)
        calls = set()

        def poll(lane):
            calls.add(lane.kind)
            gate.wait(timeout=3)
            if lane.kind == SENTINEL_WARNING:
                raise SentinelUnavailable(45)
            return 0, 0

        stop = threading.Event()
        delays = []

        def stop_after_pass(timeout):
            delays.append(timeout)
            stop.set()
            return True

        real_threading = Mock(Event=Mock(return_value=stop), Lock=threading.Lock)
        with (
            patch("botcore.local_process_lock.fcntl", None),
            patch.object(FreezeSource, "poll", poll),
            patch("botcore.management.commands.monitor_freeze_sources.threading", real_threading),
            patch.object(stop, "wait", stop_after_pass),
        ):
            log = StringIO()
            call_command("monitor_freeze_sources", stdout=log, stderr=log)
        self.assertEqual(calls, {PENDING, SENTINEL_WARNING})
        self.assertCountEqual(delays, [1, 45])
        self.assertIn("45", log.getvalue())

    def test_fixed_usdt_contract_and_wrong_account(self):
        provider = TronGridProvider("https://node.example.test", "offline", self.address.address)
        row = {"address": TARGET, "balance": 0, "trc20": [{DEFAULT_USDT_CONTRACT: "1"}, {self.address.address: "2"}]}
        with patch.object(provider, "_get", return_value={"data": [row]}):
            self.assertEqual(provider.get_freeze_balances(self.address.address, deadline=1), {"TRX": 0, "USDT": 1})
            self.assertEqual(provider.get_freeze_balances(DEFAULT_USDT_CONTRACT, deadline=1), {})
