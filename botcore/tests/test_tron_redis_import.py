from datetime import timedelta
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from botcore.models import TelegramBot, TelegramUser, TronAddress, TronAlert, TronBlockCursor
from botcore.models import TronNotification, TronSubscription, TronTransferEvent
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.redis_import import import_legacy_tron_records
from botcore.tron.redis_store import TronRedisUnavailable


class TronRedisImportTests(TestCase):
    def test_import_indexes_all_contracts_by_normalized_transaction_hash(self):
        store = MemoryTronStore(initialized=False)
        tx_id = "b7" * 32
        fields = {
            "block_number": 50, "currency": "TRX", "from_address": "from-address",
            "to_address": "to-address", "amount_sun": 100,
        }
        first = TronTransferEvent.objects.create(**fields, tx_id=tx_id, event_index=0)
        second = TronTransferEvent.objects.create(**fields, tx_id=tx_id.upper(), event_index=1)

        import_legacy_tron_records(store)

        self.assertCountEqual(store.get("events_by_tx", tx_id)["event_ids"], [first.pk, second.pk])

    def test_import_preserves_cursor_records_dedup_and_leases_without_sql_writes(self):
        store = MemoryTronStore(initialized=False)
        now = timezone.now()
        address = TronAddress.objects.create(
            address="synthetic-tron-address", label="测试地址", permission_snapshot={"active": []},
            monitoring_generation=2,
        )
        bot = TelegramBot.objects.create(name="测试机器人")
        user = TelegramUser.objects.create(telegram_id=123, first_name="测试用户")
        subscription = TronSubscription.objects.create(bot=bot, telegram_bot_id=456, user=user, address=address)
        cursor = TronBlockCursor.objects.create(last_scanned_block=50, next_block=51)
        event = TronTransferEvent.objects.create(
            block_number=50, block_timestamp=now, currency="TRX", tx_id="synthetic-transfer",
            from_address=address.address, to_address="other-address", amount_sun=100,
        )
        alert = TronAlert.objects.create(
            address=address, alert_type=TronAlert.Type.PERMISSION_CHANGED, block_number=50,
            tx_id="synthetic-permission", current_value={"active": []},
        )
        notice = TronNotification.objects.create(
            subscription=subscription, kind=TronNotification.Kind.TRANSFER, source_id=event.id,
            observed_at=now, text="测试通知", lease_id=uuid4(), lease_until=now + timedelta(seconds=60),
        )
        output = StringIO()
        with patch("botcore.management.commands.import_tron_redis.get_tron_store", return_value=store) as open_store:
            with CaptureQueriesContext(connection) as queries:
                call_command("import_tron_redis", stdout=output)
        self.assertTrue(all(
            query["sql"].lstrip().upper().startswith(("SELECT ", "SAVEPOINT ", "RELEASE "))
            for query in queries.captured_queries
        ))
        open_store.assert_called_once_with(require_initialized=False)
        self.assertIn("导入 1 个游标、1 条转账、1 条提醒、1 条通知和 1 条权限记录", output.getvalue())

        self.assertEqual(store.get("cursor", "mainnet")["next_block"], 51)
        self.assertTrue(store.get("meta", "initialized")["mainnet_cursor_established"])
        self.assertEqual(store.get("event_index", "synthetic-transfer:0")["id"], event.id)
        self.assertEqual(store.get("alerts", alert.id)["address_label"], address.label)
        self.assertEqual(store.get("alert_index", f"{address.id}:permission_changed:synthetic-permission:0")["id"], alert.id)
        self.assertEqual(store.get("permissions", address.id)["snapshot"], {"active": []})
        self.assertEqual(store.get("permissions", address.id)["generation"], 2)
        self.assertEqual(store.get("notifications", notice.id)["lease_id"], str(notice.lease_id))
        self.assertEqual(store.get("notification_index", f"{subscription.id}:transfer:{event.id}")["id"], notice.id)
        self.assertEqual(store.due_notifications(now, 10), [])
        self.assertEqual(store.due_notifications(now + timedelta(minutes=2), 10), [notice.id])
        self.assertEqual(store.atomic(lambda txn: txn.next_id("events")), event.id + 1)

        store.atomic(lambda txn: txn.put("cursor", "mainnet", {"last_scanned_block": 60, "next_block": 61}))
        self.assertIsNone(import_legacy_tron_records(store))
        self.assertEqual(store.get("cursor", "mainnet")["next_block"], 61)
        cursor.refresh_from_db()
        self.assertEqual(cursor.next_block, 51)

    def test_rejects_existing_uninitialized_redis_data(self):
        store = MemoryTronStore(initialized=False)
        store.atomic(lambda txn: txn.put("cursor", "mainnet", {"next_block": 40}))
        with self.assertRaises(TronRedisUnavailable):
            import_legacy_tron_records(store)
        self.assertIsNone(store.get("meta", "initialized"))
        self.assertEqual(store.get("cursor", "mainnet")["next_block"], 40)

    def test_import_distinguishes_uninitialized_cursor_from_pinned_genesis(self):
        cursor = TronBlockCursor.objects.create()
        TronBlockCursor.objects.create(network="other", next_block=41, last_scanned_block=40)
        for last_scanned_block in (0, -1):
            with self.subTest(last_scanned_block=last_scanned_block):
                cursor.last_scanned_block = last_scanned_block
                cursor.save(update_fields=["last_scanned_block"])
                store = MemoryTronStore(initialized=False)

                import_legacy_tron_records(store)

                self.assertEqual(store.get("cursor", "mainnet")["next_block"], 0)
                self.assertEqual(store.get("cursor", "mainnet")["last_scanned_block"], last_scanned_block)
                self.assertEqual(store.get("meta", "initialized")["mainnet_cursor_established"], last_scanned_block == -1)

    def test_reimport_upgrades_existing_cursor_without_reloading_sql_records(self):
        store = MemoryTronStore()
        cursor = {"next_block": 51, "last_scanned_block": 50}
        store.atomic(lambda txn: txn.put("cursor", "mainnet", cursor))
        with self.assertNumQueries(0):
            self.assertIsNone(import_legacy_tron_records(store))
        self.assertEqual(store.get("cursor", "mainnet"), cursor)
        self.assertTrue(store.get("meta", "initialized")["mainnet_cursor_established"])

        store.atomic(lambda txn: txn.rows.pop("cursor"))
        with self.assertNumQueries(0), self.assertRaisesMessage(TronRedisUnavailable, "扫块游标丢失或重置"):
            import_legacy_tron_records(store)
        self.assertIsNone(store.get("cursor", "mainnet"))
