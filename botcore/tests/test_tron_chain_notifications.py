from copy import deepcopy
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from django.test import TestCase

from botcore.models import (
    BarkBinding, TelegramBot, TelegramUser, TronAddress, TronAlert, TronNotification, TronSubscription,
)
from botcore.tests.test_tron_block_transfers import OWNER, RECIPIENT, TOKEN, call, native, transaction, trigger
from botcore.tests.test_tron_notification_events import FakeTransferBlockProvider
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address
from botcore.tron.notification_events import authorization_title, trc10_direction
from botcore.tron.providers import TronGridProvider
from botcore.tron.scan_cursor import load_scan_cursor
from botcore.tron.scanner import scan_blocks


def permission_update():
    return {"type": "AccountPermissionUpdateContract", "parameter": {"value": {
        "owner_address": OWNER, "owner": {"threshold": 2, "keys": [{"address": RECIPIENT, "weight": 2}]},
    }}}


def trc10_transfer(asset_name="31303030303838", amount=42, recipient=RECIPIENT):
    return {"type": "TransferAssetContract", "parameter": {"value": {
        "owner_address": OWNER, "to_address": recipient, "asset_name": asset_name, "amount": amount,
    }}}


class TronChainNotificationTests(TestCase):
    def setUp(self):
        self.store = MemoryTronStore()
        self.observed_at = datetime(2026, 12, 13, 8, tzinfo=UTC)
        self.started_at = self.observed_at - timedelta(seconds=1)
        self.bot = TelegramBot.objects.create(name="测试机器人", telegram_id=101, enabled=True)
        self.address = TronAddress.objects.create(address=hex_to_address(OWNER), admin_managed=False, label="后台标签")

    def subscribe(self, user_id, *, address=None, **fields):
        return TronSubscription.objects.create(
            bot=self.bot, telegram_bot_id=self.bot.telegram_id, address=address or self.address,
            user=TelegramUser.objects.create(telegram_id=user_id), remark="个人备注", **fields,
        )

    def test_permission_approval_and_revocation_use_resource_start_without_numeric_thresholds(self):
        subscribed = self.subscribe(
            1, resource_started_at=self.started_at, energy_threshold=10_000, bandwidth_threshold=10_000,
        )
        binding = BarkBinding.objects.create(
            bot=self.bot, telegram_bot_id=self.bot.telegram_id, user=subscribed.user,
            device_key="synthetic-bark-key", enabled_since=self.started_at,
        )
        self.subscribe(2, transfer_started_at=self.started_at)
        self.subscribe(3, resource_started_at=self.observed_at)
        self.subscribe(4, resource_started_at=None)
        block = FakeTransferBlockProvider(transaction(
            permission_update(), trigger(call("095ea7b3", 2**256 - 1)), trigger(call("095ea7b3", 0)),
            tx_id="Ab" * 32,
        ), self.observed_at)

        result = scan_blocks(block, store=self.store)
        self.assertEqual((result["alerts"], result["notifications"]), (3, 1))
        notice, = self.store.records("notifications")
        bark, = self.store.records("bark_notifications")
        self.assertEqual((bark["id"], bark["version"]), (notice["id"], binding.version.hex))
        self.assertNotIn("bark_version", str(notice))
        self.assertEqual(notice["subscription_id"], subscribed.pk)
        self.assertEqual(datetime.fromisoformat(notice["observed_at"]), self.observed_at)
        self.assertNotIn("后台标签", str(notice))
        self.assertNotIn("个人备注", str(notice))
        parts = [notice, *notice["tx_parts"]]
        self.assertEqual([part["alert_type"] for part in parts], [
            TronAlert.Type.PERMISSION_CHANGED,
            TronAlert.Type.AUTHORIZATION_CHANGED,
            TronAlert.Type.AUTHORIZATION_CHANGED,
        ])
        self.assertEqual([part["source_id"] for part in parts], [a["id"] for a in self.store.records("alerts")])
        for child in notice["tx_parts"]:
            self.assertNotIn("subscription_id", child)
            self.assertNotIn("observed_at", child)
        for part, title in zip(parts, ["账户权限变动提醒", "合约授权提醒", "取消合约授权提醒"], strict=True):
            self.assertEqual(part["kind"], TronNotification.Kind.RESOURCE)
            self.assertIn(title, part["text"])
            alert = self.store.get("alerts", part["source_id"])
            self.assertEqual(alert["alert_type"], part["alert_type"])
            self.assertEqual(alert["block_timestamp"], notice["observed_at"])
            key = f"{subscribed.pk}:resource:{part['source_id']}"
            self.assertEqual(self.store.get("notification_index", key), {"id": notice["id"]})

        self.store.atomic(lambda txn: txn.put("cursor", "mainnet", {"next_block": 100, "last_scanned_block": 99}))
        block.block["transactions"][0]["txID"] = "ab" * 32
        replay = scan_blocks(block, store=self.store)
        self.assertEqual((replay["alerts"], replay["notifications"]), (0, 0))
        self.assertEqual(self.store.records("notifications"), [notice])

    def test_no_delivery_for_undated_failed_or_malformed_contracts(self):
        self.subscribe(1, resource_started_at=self.started_at)
        undated = FakeTransferBlockProvider(transaction(permission_update()), None)
        first = scan_blocks(undated, store=self.store)
        self.assertEqual((first["alerts"], first["notifications"]), (1, 0))
        malformed = FakeTransferBlockProvider(transaction(
            trigger(call("095ea7b3", 0)[:-2]), trigger(call("095ea7b3", 1), contract="invalid"),
            trigger("095ea7b3" + "ff" * 64),
        ), self.observed_at, height=101)
        malformed.block["transactions"].append(transaction(permission_update(), status="REVERT", tx_id="failed"))
        second = scan_blocks(malformed, store=self.store)
        self.assertEqual((second["alerts"], second["notifications"]), (0, 0))
        self.assertFalse(self.store.records("notifications"))

    def test_invalid_allowance_or_address_never_implies_revocation(self):
        state = {
            "owner_address": self.address.address, "contract_address": hex_to_address(TOKEN),
            "spender_address": hex_to_address(RECIPIENT), "amount_raw": "0",
        }
        for amount in (0, False, None, "", "00", "０", "-1", "0.0", str(2**256), "9" * 79):
            with self.subTest(amount=amount):
                self.assertIsNone(authorization_title({**state, "amount_raw": amount}, self.address.address))
        for field in ("owner_address", "contract_address", "spender_address"):
            with self.subTest(field=field):
                self.assertIsNone(authorization_title({**state, field: "invalid"}, self.address.address))
        self.assertIsNone(authorization_title(state, hex_to_address(RECIPIENT)))

    def history_row(self, amount, height=90, *, contract=TOKEN, status="SUCCESS"):
        return {
            **transaction(trigger(call("095ea7b3", amount), contract), status=status, tx_id=f"{height:02x}" * 32),
            "blockNumber": height,
            "block_timestamp": int(self.observed_at.timestamp() * 1000) - (100 - height) * 3000,
        }

    def revoke_block(self, *rows):
        block = FakeTransferBlockProvider(
            transaction(trigger(call("095ea7b3", 0)), tx_id="ab" * 32), self.observed_at,
        )
        block.iter_prior_transactions = Mock(return_value=rows)
        return block

    def test_revocation_freezes_last_successful_approval_for_all_subscribers(self):
        self.subscribe(1, resource_started_at=self.started_at)
        self.subscribe(2, resource_started_at=self.started_at)
        other_owner = self.history_row(3, 99)
        other_owner["raw_data"]["contract"][0]["parameter"]["value"]["owner_address"] = RECIPIENT
        other_spender = self.history_row(4, 98)
        other_spender["raw_data"]["contract"][0]["parameter"]["value"]["data"] = (
            "095ea7b3" + "0" * 24 + TOKEN[2:] + f"{4:064x}"
        )
        block = self.revoke_block(
            other_owner, other_spender, self.history_row(5, 97, contract=OWNER),
            self.history_row(6, 96, status="REVERT"), self.history_row(111_000_000), self.history_row(9, 82),
        )
        result = scan_blocks(block, store=self.store)
        self.assertEqual((result["alerts"], result["notifications"]), (1, 2))
        block.iter_prior_transactions.assert_called_once()
        self.assertEqual(block.iter_prior_transactions.call_args.args, (
            self.address.address, int(self.observed_at.timestamp() * 1000),
        ))
        alert, = self.store.records("alerts")
        self.assertEqual(alert["current_value"]["amount_raw"], "0")
        self.assertEqual(alert["previous_value"], {**alert["current_value"], "amount_raw": "111000000"})
        self.store.atomic(lambda txn: txn.put("cursor", "mainnet", {"next_block": 100, "last_scanned_block": 99}))
        block.iter_prior_transactions.return_value = [self.history_row(7)]
        self.assertEqual(scan_blocks(block, store=self.store)["notifications"], 0)
        self.assertEqual(self.store.records("alerts"), [alert])

    def test_history_failure_or_ambiguous_order_cannot_replace_an_unknown_amount(self):
        self.subscribe(1, resource_started_at=self.started_at)
        older = self.history_row(111, 85)
        for rows in (
            [], [self.history_row(0), older], [self.history_row(1), self.history_row(2), older],
            [self.history_row(1, 100), older], [{**self.history_row(1), "ret": []}, older],
            [{**self.history_row(1), "txID": "ab" * 32}, older], TimeoutError(), ValueError(),
        ):
            with self.subTest(history=rows):
                block = self.revoke_block()
                if isinstance(rows, list):
                    block.iter_prior_transactions.return_value = rows
                else:
                    block.iter_prior_transactions.side_effect = rows
                store = MemoryTronStore()
                self.assertEqual(scan_blocks(block, store=store)["notifications"], 1)
                self.assertEqual(store.records("alerts")[0]["previous_value"], {})
                self.assertEqual(store.get("cursor", "mainnet")["next_block"], 101)

    def test_no_history_request_without_an_eligible_revocation(self):
        self.subscribe(1, transfer_started_at=self.started_at)
        self.subscribe(2, resource_started_at=self.observed_at)
        block = self.revoke_block()
        self.assertEqual(scan_blocks(block, store=self.store)["notifications"], 0)
        block.iter_prior_transactions.assert_not_called()
        self.subscribe(3, resource_started_at=self.started_at)
        block.block["transactions"].insert(0, transaction(trigger(call("095ea7b3", 10)), tx_id="cd" * 32))
        self.assertEqual(scan_blocks(block, store=MemoryTronStore())["notifications"], 2)
        block.iter_prior_transactions.assert_not_called()

    def test_damaged_call_cannot_be_skipped_to_use_an_older_approval(self):
        self.subscribe(1, resource_started_at=self.started_at)
        for data in ("095ea7", "095ea7b3", "--invalid--", "095ea7b3f", None):
            with self.subTest(data=data):
                broken = self.history_row(0, 99)
                broken["raw_data"]["contract"][0]["parameter"]["value"]["data"] = data
                store = MemoryTronStore()
                scan_blocks(self.revoke_block(broken, self.history_row(111)), store=store)
                self.assertEqual(store.records("alerts")[0]["previous_value"], {})

    def test_history_page_limit_cannot_confirm_the_final_partially_read_block(self):
        self.subscribe(1, resource_started_at=self.started_at)
        provider = TronGridProvider("https://example.test", "synthetic")
        block = self.revoke_block()
        block.iter_prior_transactions = provider.iter_prior_transactions
        pages = []
        for page in range(3):
            rows = [
                {**self.history_row(1, 99 - page, contract=OWNER), "txID": f"{index + 100 * page:064x}"}
                for index in range(100)
            ]
            pages.append({"data": rows, "meta": {"fingerprint": f"page-{page + 1}"}})
        # 第 300 笔与第 301 笔可能同块，未读完整块时不可确认最后一笔授权。
        pages[2]["data"][-1] = self.history_row(111_000_000, 90)
        pages.append({"data": [{**self.history_row(0, 90), "txID": "ef" * 32}]})
        with patch.object(provider, "_get", side_effect=pages) as read:
            self.assertEqual(scan_blocks(block, store=self.store)["notifications"], 1)
        self.assertEqual(read.call_count, 3)
        self.assertEqual(self.store.records("alerts")[0]["previous_value"], {})

    def test_invalid_permissions_do_not_replace_the_last_valid_state_or_generate_notifications(self):
        self.subscribe(1, resource_started_at=self.started_at)
        malformed = []
        for fields in (
            {}, {"owner": {"threshold": True}}, {"owner": {"threshold": 2.4}},
            {"owner": {"threshold": "invalid"}}, {"owner": {"threshold": 0}},
            {"owner": {"threshold": 1, "keys": [{"address": RECIPIENT, "weight": False}]}},
            {"owner": {"threshold": 1}, "actives": [{"threshold": 1, "id": -1}]},
        ):
            contract = permission_update()
            contract["parameter"]["value"] = {"owner_address": OWNER, **fields}
            malformed.append(contract)
        block = FakeTransferBlockProvider(transaction(permission_update(), *malformed), self.observed_at)
        result = scan_blocks(block, store=self.store)
        self.assertEqual((result["alerts"], result["notifications"]), (1, 1))
        snapshot = self.store.get("permissions", self.address.pk)["snapshot"]
        self.assertEqual(snapshot["owner_permission"]["threshold"], 2)

    def test_trc10_notifies_both_ends_and_self_once_without_creating_payment_events(self):
        sender = self.subscribe(1, resource_started_at=self.started_at, incoming_only=True)
        recipient = TronAddress.objects.create(address=hex_to_address(RECIPIENT), admin_managed=False)
        receiver = self.subscribe(2, address=recipient, resource_started_at=self.started_at)
        self.subscribe(3, address=recipient, transfer_started_at=self.started_at)
        self.subscribe(4, resource_started_at=self.observed_at)
        block = FakeTransferBlockProvider(transaction(
            trc10_transfer(amount=2**63 - 1), trc10_transfer("1000088", "42", OWNER), tx_id="Ab" * 32,
        ), self.observed_at)
        result = scan_blocks(block, store=self.store)
        self.assertEqual((result["events"], result["matched"], result["alerts"], result["notifications"]), (0, 0, 3, 2))
        self.assertFalse(self.store.records("events"))
        self.assertFalse(self.store.records("transfer_daily"))
        alerts = self.store.records("alerts")
        self.assertEqual([a["address"] for a in alerts], [self.address.pk, recipient.pk, self.address.pk])
        self.assertEqual([a["event_index"] for a in alerts], [0, 0, 1])
        self.assertEqual(alerts[0]["current_value"], {
            "from_address": self.address.address, "to_address": recipient.address,
            "token_id": "1000088", "amount_raw": str(2**63 - 1),
        })
        self.assertEqual(alerts[1]["current_value"], alerts[0]["current_value"])
        self.assertIsNone(trc10_direction(alerts[0]["current_value"], hex_to_address(TOKEN)))
        self.assertIsNone(trc10_direction({**alerts[0]["current_value"], "amount_raw": 42}, self.address.address))
        self.assertEqual(alerts[2]["current_value"]["token_id"], "1000088")
        self.assertEqual(alerts[2]["current_value"]["amount_raw"], "42")
        sent, received = self.store.records("notifications")
        self.assertEqual((sent["subscription_id"], received["subscription_id"]), (sender.pk, receiver.pk))
        self.assertFalse(received.get("tx_parts"))
        parts = [sent, received, *sent["tx_parts"]]
        self.assertEqual([part["source_id"] for part in parts], [alert["id"] for alert in alerts])
        for part, direction in zip(parts, ["支出", "收入", "自转账"], strict=True):
            self.assertEqual(part["kind"], TronNotification.Kind.RESOURCE)
            self.assertEqual(part["alert_type"], TronAlert.Type.TRC10_TRANSFER)
            self.assertIn(direction, part["text"])
        self.store.atomic(lambda txn: txn.put("cursor", "mainnet", {"next_block": 100, "last_scanned_block": 99}))
        block.block["transactions"][0]["txID"] = "AB" * 32
        replay = scan_blocks(block, store=self.store)
        self.assertEqual((replay["alerts"], replay["notifications"]), (0, 0))

    def test_trc10_rejects_malformed_ids_amounts_and_addresses_without_losing_valid_alert(self):
        self.subscribe(1, resource_started_at=self.started_at)
        invalid = [
            trc10_transfer(asset_name=value) for value in (
                "", None, True, "BTT", "１０００８８８", "0000001", "313030303038", "3130303030383",
                "3130303030383f", "31303030303800", "ffffffffffffff", str(2**63).encode().hex(),
            )
        ] + [
            trc10_transfer(amount=value) for value in (True, False, 0, -1, 1.5, 2**63, "", "0", "1.5", "9" * 20)
        ] + [trc10_transfer(recipient="bad")]
        block = FakeTransferBlockProvider(transaction(*invalid, trc10_transfer()), self.observed_at)
        block.block["transactions"].append(transaction(trc10_transfer(), tx_id="failed", status="REVERT"))
        result = scan_blocks(block, store=self.store)
        self.assertEqual((result["alerts"], result["notifications"]), (1, 1))
        alert, = self.store.records("alerts")
        self.assertEqual(alert["event_index"], len(invalid))

    def test_mixed_block_retries_without_sql_or_duplicate_notices(self):
        both = self.subscribe(1, resource_started_at=self.started_at, transfer_started_at=self.started_at)
        resources = self.subscribe(2, resource_started_at=self.started_at)
        block = FakeTransferBlockProvider(
            transaction(native(1_000_000), permission_update(), tx_id="cd" * 32), self.observed_at,
        )
        load_scan_cursor(self.store, 100)
        with patch.object(self.store, "_commit", side_effect=RuntimeError("模拟提交失败")):
            with self.assertRaisesRegex(RuntimeError, "模拟提交失败"):
                scan_blocks(block, store=self.store)
        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 100)
        for collection in ("notifications", "notification_index", "permissions", "alerts", "alert_index"):
            self.assertFalse(self.store.records(collection))

        def replay(callback):
            def twice(txn):
                with self.assertNumQueries(0):
                    callback(deepcopy(txn))
                    return callback(txn)

            return MemoryTronStore.atomic(self.store, twice)

        # 有效哈希还会在事务前检查商城收款地址和待审核订单，事务内两次执行都不得访问 SQL。
        with patch.object(self.store, "atomic", side_effect=replay), self.assertNumQueries(4):
            result = scan_blocks(block, store=self.store)
        self.assertEqual(result["notifications"], 2)
        self.assertEqual(self.store.get("cursor", "mainnet")["next_block"], 101)
        notices = {n["subscription_id"]: n for n in self.store.records("notifications")}
        mixed, resource = notices[both.pk], notices[resources.pk]
        self.assertEqual((mixed["kind"], resource["kind"]), ("transfer", "resource"))
        self.assertFalse(resource.get("tx_parts"))
        part, = mixed["tx_parts"]
        self.assertEqual(part["kind"], "resource")
        self.assertEqual(part["source_id"], resource["source_id"])
        self.assertEqual(part["alert_type"], TronAlert.Type.PERMISSION_CHANGED)
        self.assertEqual(mixed["daily_totals"]["expense_sun"], 1_000_000)
        for sub, source, target in ((both, mixed, mixed), (both, part, mixed), (resources, resource, resource)):
            key = f"{sub.pk}:{source['kind']}:{source['source_id']}"
            self.assertEqual(self.store.get("notification_index", key), {"id": target["id"]})
