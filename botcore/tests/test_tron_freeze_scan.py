"""离线核对多签提案从区块、回执、Redis 到投递的完整路径。"""

from datetime import timedelta
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from botcore.bot.transport import TelegramBotIdentity
from botcore.bot.tron_notification_delivery import TronNotificationDelivery
from botcore.crypto import encrypt_text
from botcore.models import TelegramBot, TelegramUser, TronAddress, TronSubscription
from botcore.tests.test_tron_notification_events import FakeTransferBlockProvider
from botcore.tests.test_tron_usdt_freeze import (
    CONFIRM, CONFIRMED, EXECUTE, EXECUTED, FROZEN, OTHER, STAMP, SUBMITTED, TARGET, TIME, TX_ID,
    receipt, submit, transaction, value,
)
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address
from botcore.tron.freeze_monitor import retry_freeze_checks
from botcore.tron.providers import TronGridProvider
from botcore.tron.redis_store import TronRedisUnavailable
from botcore.tron.scanner import scan_blocks


EXECUTION_TX = "dc" * 32


class FreezeScanTests(TestCase):
    def setUp(self):
        self.now = TIME
        self.enterContext(patch("django.utils.timezone.now", side_effect=lambda: self.now))
        self.store = MemoryTronStore()
        self.bot = TelegramBot.objects.create(
            name="离线", enabled=True, telegram_id=101, token_ciphertext=encrypt_text("101:offline"),
        )
        self.target = TronAddress.objects.create(address=hex_to_address(TARGET))
        self.started = TIME - timedelta(seconds=1)
        self.sub = self.subscribe(200, transfer_started_at=self.started, incoming_only=True)
        self.transport = Mock()
        self.transport.get_me.return_value = TelegramBotIdentity(101, "离线", None)
        self.delivery = TronNotificationDelivery(lambda _: self.transport, store=self.store)

    def subscribe(self, number, **settings):
        return TronSubscription.objects.create(
            bot=self.bot, telegram_bot_id=101, user=TelegramUser.objects.create(telegram_id=number),
            address=self.target, **settings,
        )

    def block(self, *, executed=False, height=7):
        tx_id = EXECUTION_TX if executed else TX_ID
        tx = transaction(value(CONFIRM if executed else submit()), tx_id=tx_id)
        provider = FakeTransferBlockProvider(tx, self.now, height=height)
        proof = receipt(CONFIRMED, FROZEN, EXECUTED) if executed else receipt(SUBMITTED, CONFIRMED)
        proof.update(id=tx_id, blockNumber=height, blockTimeStamp=round(self.now.timestamp() * 1000))
        provider.get_transaction_receipt = Mock(return_value=proof)
        return provider

    def scan(self, provider):
        return scan_blocks(provider, store=self.store)

    def deliver(self):
        return self.delivery.deliver_batch(stopping=lambda: False)

    @override_settings(TRON_REDIS_URL="redis://example.test/0")
    def test_early_warning_result_and_api_evidence(self):
        self.subscribe(201, resource_started_at=self.started)
        self.subscribe(202, transfer_started_at=self.started, resource_started_at=self.started)
        self.subscribe(203, transfer_started_at=TIME)
        self.subscribe(204)
        provider = self.block()
        result = self.scan(provider)
        self.assertEqual((result["alerts"], result["notifications"]), (1, 3))
        self.assertEqual(self.deliver()["sent"], 3)
        self.assertIn("USDT 冻结预警", self.transport.send_message.call_args.args[1])
        self.assertEqual(self.store.records("events"), [])
        self.assertEqual(self.store.records("recharge_checks"), [])
        self.now += timedelta(minutes=10)
        result = self.scan(self.block(executed=True, height=8))
        self.assertEqual((result["alerts"], result["notifications"]), (1, 4))
        self.assertEqual(self.deliver()["sent"], 4)
        self.assertIn("冻结已执行", self.transport.send_message.call_args.args[1])
        with patch("botcore.api.tron.views.get_tron_store", return_value=self.store):
            for kind, tx in (("usdt_freeze_proposed", TX_ID), ("usdt_frozen", EXECUTION_TX)):
                response = APIClient().get("/api/tron/alerts/", {"alert_type": kind})
                self.assertEqual(response.status_code, 200)
                row, = response.json()["results"]
                self.assertEqual((row["address_value"], row["tx_id"]), (self.target.address, tx))
                self.assertEqual(row["current_value"]["submission_tx_id"], TX_ID)
                self.assertEqual(row["current_value"]["proposal_id"], str(2**256 - 1))
        self.store.atomic(lambda txn: txn.put("cursor", "mainnet", {"next_block": 7, "last_scanned_block": 6}))
        self.assertEqual(self.scan(provider)["alerts"], 0)
        self.assertEqual(len(self.store.records("notifications")), 7)

    def test_execution_cancels_queued_warning(self):
        self.scan(self.block())
        self.now += timedelta(seconds=3)
        self.scan(self.block(executed=True, height=8))
        result = self.deliver()
        self.assertEqual((result["sent"], result["cancelled"]), (1, 1))
        self.assertEqual(self.store.get("alerts", 1)["resolved_by_tx_id"], EXECUTION_TX)

    def test_same_block_submitted_and_executed_in_separate_transactions(self):
        provider = self.block()
        execution = self.block(executed=True)
        provider.block["transactions"].extend(execution.block["transactions"])
        provider.get_transaction_receipt.side_effect = [
            provider.get_transaction_receipt.return_value, execution.get_transaction_receipt.return_value,
        ]
        stats = self.scan(provider)
        self.assertEqual((stats["alerts"], stats["notifications"]), (2, 1))
        self.assertEqual(self.store.get("notifications", 1)["alert_type"], "usdt_frozen")

    def test_delayed_submission_receipt_after_execution_is_history_only(self):
        provider = self.block()
        proof = provider.get_transaction_receipt.return_value
        provider.get_transaction_receipt.side_effect = TimeoutError()
        self.assertEqual(self.scan(provider)["last_scanned_block"], 7)
        self.assertEqual(len(self.store.records("freeze_checks")), 1)
        self.assertFalse(self.store.records("alerts"))
        self.now += timedelta(seconds=3)
        execution = self.block(executed=True, height=8)
        execution.get_transaction_receipt.side_effect = [execution.get_transaction_receipt.return_value, proof]
        stats = self.scan(execution)
        self.assertEqual((stats["alerts"], stats["notifications"]), (2, 1))
        self.assertEqual(self.store.get("alerts", 1)["current_value"]["submission_tx_id"], TX_ID)
        self.assertEqual(self.store.get("alerts", 2)["resolved_by_tx_id"], EXECUTION_TX)
        self.assertFalse(self.store.records("freeze_check_index"))
        self.assertFalse(self.store.records("freeze_checks"))
        self.assertEqual(self.deliver()["sent"], 1)

    def test_retry_without_new_blocks_and_atomic_rollback(self):
        provider = self.block()
        provider.get_transaction_receipt.side_effect = [{}, {}, receipt(SUBMITTED, CONFIRMED), receipt(SUBMITTED, CONFIRMED)]
        self.scan(provider)
        self.now += timedelta(seconds=2)
        self.scan(provider)
        self.assertEqual(self.store.get("freeze_checks", 1)["attempts"], 1)
        self.assertFalse(self.store.due_freeze_checks(self.now, 1))
        self.now += timedelta(seconds=5)
        with patch.object(self.store, "_commit", side_effect=TronRedisUnavailable()), self.assertRaises(TronRedisUnavailable):
            self.scan(provider)
        self.assertEqual(len(self.store.records("freeze_checks")), 1)
        self.assertFalse(self.store.records("alerts"))
        self.assertEqual(self.scan(provider)["notifications"], 1)
        self.assertFalse(self.store.due_freeze_checks(self.now, 1))
        with patch.object(self.store, "due_freeze_checks", return_value=[1]):
            self.assertEqual(retry_freeze_checks(provider, self.store), (0, 0))

    def test_known_freeze_execution_without_blacklist_log_is_retried(self):
        self.scan(self.block())
        execution = self.block(executed=True, height=8)
        incomplete = receipt(EXECUTED)
        incomplete.update(
            id=EXECUTION_TX, blockNumber=8, blockTimeStamp=round(self.now.timestamp() * 1000),
        )
        execution.get_transaction_receipt.return_value = incomplete
        stats = self.scan(execution)
        self.assertEqual(stats["last_scanned_block"], 8)
        check, = self.store.records("freeze_checks")
        self.assertEqual(check["target_address"], self.target.address)

        self.now += timedelta(seconds=3)
        complete = receipt(FROZEN, EXECUTED)
        complete.update(
            id=EXECUTION_TX, blockNumber=8, blockTimeStamp=round(TIME.timestamp() * 1000),
        )
        execution.get_transaction_receipt.return_value = complete
        self.assertEqual(retry_freeze_checks(execution, self.store), (1, 1))
        self.assertFalse(self.store.records("freeze_checks"))
        self.assertEqual(self.store.get("alerts", 2)["alert_type"], "usdt_frozen")

    def test_irrelevant_or_unmonitored_calls_do_not_notify(self):
        provider = self.block()
        provider.block["transactions"] = [transaction(value(submit(), OTHER))]
        self.assertEqual(self.scan(provider)["alerts"], 0)
        provider.get_transaction_receipt.assert_not_called()
        self.target.enabled = False
        self.target.save()
        self.assertEqual(self.scan(self.block(height=8))["notifications"], 0)
        self.assertFalse(self.store.records("alerts"))

    def test_receipt_recovery_rechecks_target_from_this_batch_then_from_redis(self):
        submission = self.block()
        execution = self.block(executed=True, height=8)
        proof = execution.get_transaction_receipt.return_value
        incomplete = {**proof, "log": [EXECUTED]}
        submission.get_transaction_receipt.side_effect = TimeoutError()
        execution.get_transaction_receipt.side_effect = [
            TimeoutError(), receipt(SUBMITTED), incomplete, incomplete, proof,
        ]
        self.scan(submission)
        self.scan(execution)
        self.assertEqual(len(self.store.records("freeze_checks")), 2)
        self.now += timedelta(seconds=2)
        self.assertEqual(retry_freeze_checks(execution, self.store), (1, 1))
        self.assertEqual(self.store.get("freeze_checks", 2)["attempts"], 1)
        self.now += timedelta(seconds=5)
        self.assertEqual(retry_freeze_checks(execution, self.store), (0, 0))
        self.assertEqual(self.store.get("freeze_checks", 2)["attempts"], 2)
        self.now += timedelta(seconds=15)
        self.assertEqual(retry_freeze_checks(execution, self.store), (1, 1))
        self.assertFalse(self.store.records("freeze_checks"))
        self.assertEqual(self.store.get("alerts", 1)["resolved_by_tx_id"], EXECUTION_TX)
        self.assertEqual(self.deliver()["sent"], 1)

    def test_empty_multisig_deposit_is_valid_after_read_by_height(self):
        provider = TronGridProvider("https://api.trongrid.io", "offline")
        call = {**value(""), "call_value": 1}
        del call["data"]
        block = {
            "block_header": {"raw_data": {"timestamp": STAMP, "number": 7}},
            "transactions": [transaction(call)],
        }
        with patch.object(provider, "_post", side_effect=[block, block]) as post:
            stats = self.scan(provider)
        self.assertEqual((stats["last_scanned_block"], stats["alerts"]), (7, 0))
        self.assertEqual([call.args[0] for call in post.call_args_list], [
            "/wallet/getnowblock", "/wallet/getblockbynum",
        ])

    def test_truncated_numbered_block_preserves_cursor(self):
        provider = TronGridProvider("https://api.trongrid.io", "offline")
        block = {
            "block_header": {"raw_data": {"timestamp": STAMP, "number": 7}},
            "transactions": [transaction(value(submit()[:280]))],
        }
        with patch.object(provider, "_post", side_effect=[block, block]), self.assertRaises(ValueError):
            self.scan(provider)
        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 7)
        self.assertFalse(self.store.records("alerts"))

    def test_truncated_tip_requires_full_block_before_commit(self):
        for data in (submit()[:8], submit()[:280], CONFIRM[:8], EXECUTE[:8]):
            with self.subTest(data=data):
                provider = TronGridProvider("https://api.trongrid.io", "offline")
                header = {"raw_data": {"timestamp": STAMP, "number": 7}}
                block = {"block_header": header, "transactions": [transaction(value(data))]}
                complete = {"block_header": header, "transactions": [transaction(value(submit()))]}
                with (
                    patch.object(provider, "_post", side_effect=[block, complete, receipt(SUBMITTED, CONFIRMED)]) as post,
                    patch.object(provider, "_get", return_value={"data": []}),
                ):
                    stats = scan_blocks(provider, store=MemoryTronStore())
                self.assertEqual(stats["notifications"], 1)
                self.assertEqual([call.args[0] for call in post.call_args_list], [
                    "/wallet/getnowblock", "/wallet/getblockbynum", "/wallet/gettransactioninfobyid",
                ])
