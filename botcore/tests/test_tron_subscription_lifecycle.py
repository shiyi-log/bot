import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.db import OperationalError, connection, connections
from django.db.migrations.executor import MigrationExecutor
from django.db.models.deletion import Collector
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from botcore.admin import TronAddressAdmin
from botcore.bot.transport import TelegramBotAPITransport, TelegramBotIdentity
from botcore.bot.tron_notification_delivery import TronNotificationDelivery
from botcore.bot.updates import handle_update
from botcore.models import (
    TelegramBot,
    TelegramBotButton,
    TelegramUpdateReceipt,
    TelegramUser,
    TronAddress,
    TronNotification,
    TronSubscription,
    TronSubscriptionDraft,
)
from botcore.tests.test_tron_notification_events import FakeTransferBlockProvider, RECIPIENT_HEX, native_transfer
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address
from botcore.tron.monitoring import apply_snapshot
from botcore.tron.providers import TronSnapshot
from botcore.tron.scanner import scan_blocks
from botcore.tron.subscriptions import eligible_addresses


FIRST_ADDRESS = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"
SECOND_ADDRESS = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"


class TronSubscriptionLifecycleTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.bot = TelegramBot.objects.create(name="监控机器人", enabled=True)
        self.user = TelegramUser.objects.create(telegram_id=123)
        self.observed_at = timezone.now()

    def subscribe(self, address):
        return TronSubscription.objects.create(
            bot=self.bot, telegram_bot_id=456, user=self.user, address=address,
            transfer_started_at=self.observed_at - timedelta(seconds=10),
        )

    def make_pending(self, subscription):
        return TronNotification.objects.create(
            subscription=subscription, kind=TronNotification.Kind.TRANSFER, source_id=1,
            observed_at=self.observed_at, text="转账监听测试",
        )

    def test_existing_and_self_service_addresses_have_separate_collection_lifecycles(self):
        managed = TronAddress.objects.create(address=FIRST_ADDRESS)
        self_service = TronAddress.objects.create(address=SECOND_ADDRESS, admin_managed=False)
        self.assertCountEqual(eligible_addresses(), [managed])
        self.subscribe(self_service)
        self.assertCountEqual(eligible_addresses(), [managed, self_service])
        self_service.subscriptions.update(transfer_started_at=None)
        self.assertCountEqual(eligible_addresses(), [managed])
        self_service.subscriptions.update(resource_started_at=self.observed_at)
        self.assertCountEqual(eligible_addresses(), [managed, self_service])
        self_service.subscriptions.all().delete()
        self.assertCountEqual(eligible_addresses(), [managed])
        self.assertTrue(TronAddress.objects.get(pk=self_service.pk).enabled)

    def test_admin_disable_preserves_archive_and_resume_starts_from_new_time(self):
        address = TronAddress.objects.create(address=FIRST_ADDRESS)
        subscription = self.subscribe(address)
        pending = self.make_pending(subscription)
        endpoint = f"/api/tron/addresses/{address.pk}/"

        response = self.client.patch(endpoint, {"enabled": False}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("subscriptions", response.data)
        self.assertNotIn("admin_managed", response.data)
        self.assertFalse(eligible_addresses().filter(pk=address.pk).exists())
        pending.refresh_from_db()
        subscription.refresh_from_db()
        self.assertEqual(pending.status, TronNotification.Status.PENDING)
        self.assertLess(subscription.transfer_started_at, self.observed_at)

        response = self.client.patch(endpoint, {"enabled": True}, format="json")
        self.assertEqual(response.status_code, 200)
        subscription.refresh_from_db()
        self.assertGreater(subscription.transfer_started_at, self.observed_at)
        self.assertIsNone(subscription.resource_started_at)
        self.assertEqual(subscription.usdt_threshold_sun, 1_000_000)
        pending.refresh_from_db()
        self.assertEqual(pending.status, TronNotification.Status.PENDING)

    def test_admin_address_change_does_not_retarget_existing_subscription(self):
        address = TronAddress.objects.create(
            address=FIRST_ADDRESS, label="测试地址", balance_sun=456, usdt_balance_sun=789,
            resource_snapshot={"energy_available": 123}, resource_sampled_at=self.observed_at,
            status=TronAddress.Status.OK, last_checked_at=self.observed_at,
        )
        subscription = self.subscribe(address)
        pending = self.make_pending(subscription)
        response = self.client.patch(
            f"/api/tron/addresses/{address.pk}/", {"address": SECOND_ADDRESS}, format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["address"], SECOND_ADDRESS)
        self.assertEqual(response.data["label"], "测试地址")
        self.assertEqual(response.data["status"], TronAddress.Status.PENDING)
        address.refresh_from_db()
        self.assertIsNone(address.resource_sampled_at)
        self.assertEqual(address.resource_snapshot, {})
        self.assertFalse(TronSubscription.objects.filter(pk=subscription.pk).exists())
        self.assertFalse(TronNotification.objects.filter(pk=pending.pk).exists())

    def test_admin_label_edit_preserves_a_more_recent_monitoring_snapshot(self):
        address = TronAddress.objects.create(address=FIRST_ADDRESS)
        self.client.force_login(get_user_model().objects.create_superuser("snapshot-admin"))
        endpoint = f"/admin/botcore/tronaddress/{address.pk}/change/"
        form = self.client.get(endpoint).context["adminform"].form
        snapshot = {
            "balance_sun": 543210, "usdt_balance_sun": 123456, "last_checked_at": self.observed_at,
            "last_transaction_id": "example", "resource_snapshot": {"energy_available": 123},
            "permission_snapshot": {"owner_permission": {"threshold": 1}}, "status": TronAddress.Status.OK,
        }
        TronAddress.objects.filter(pk=address.pk).update(**snapshot)
        response = self.client.post(endpoint, {
            "address": FIRST_ADDRESS, "label": "已修改", "enabled": "on",
            "balance_sun": 0, "usdt_balance_sun": 0, "status": TronAddress.Status.PENDING,
        })
        self.assertEqual(response.status_code, 302)
        address.refresh_from_db()
        self.assertEqual(address.label, "已修改")
        for field, expected in snapshot.items():
            self.assertEqual(getattr(address, field), expected)
        self.assertCountEqual(form.fields, ["address", "enabled", "label"])


class TronSubscriptionMigrationTests(TransactionTestCase):
    def migrate(self, name):
        targets = [("botcore", name)]
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        return MigrationExecutor(connection).loader.project_state(targets).apps

    @staticmethod
    def restore_latest_schema():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_upgrade_preserves_existing_address_and_cursor(self):
        self.addCleanup(self.restore_latest_schema)
        before = self.migrate("0017_operation_logs")
        Address = before.get_model("botcore", "TronAddress")
        Cursor = before.get_model("botcore", "TronBlockCursor")
        old = Address.objects.create(address=FIRST_ADDRESS, enabled=False, balance_sun=125)
        Cursor.objects.create(network="mainnet", next_block=81, last_scanned_block=80)

        after = self.migrate("0019_private_support")
        address = after.get_model("botcore", "TronAddress").objects.get(pk=old.pk)
        cursor = after.get_model("botcore", "TronBlockCursor").objects.get(network="mainnet")
        self.assertTrue(address.admin_managed)
        self.assertFalse(address.enabled)
        self.assertEqual(address.balance_sun, 125)
        self.assertIsNone(address.resource_sampled_at)
        self.assertEqual(cursor.next_block, 81)
        self.assertFalse(after.get_model("botcore", "TronSubscription").objects.exists())

    def test_private_support_upgrade_preserves_existing_bot_and_user(self):
        self.addCleanup(self.restore_latest_schema)
        before = self.migrate("0018_tron_subscriptions")
        bot = before.get_model("botcore", "TelegramBot").objects.create(
            name="原有机器人", enabled=True, telegram_id=456,
        )
        user = before.get_model("botcore", "TelegramUser").objects.create(telegram_id=123)

        after = self.migrate("0019_private_support")
        upgraded_bot = after.get_model("botcore", "TelegramBot").objects.get(pk=bot.pk)
        self.assertTrue(upgraded_bot.enabled)
        self.assertEqual(upgraded_bot.telegram_id, 456)
        self.assertIsNone(upgraded_bot.private_support_retry_at)
        self.assertEqual(after.get_model("botcore", "TelegramUser").objects.get(pk=user.pk).telegram_id, 123)
        self.assertFalse(after.get_model("botcore", "BotSupportSettings").objects.exists())


class TronSubscriptionDeliveryWorkflowTests(TestCase):
    def test_private_menu_subscription_delivers_transfer_and_resource_events(self):
        bot = TelegramBot.objects.create(
            name="TRON 订阅测试", enabled=True, telegram_id=456, token_env_var="TRON_WORKFLOW_TEST_TOKEN",
        )
        button = TelegramBotButton.objects.create(bot=bot, text="地址监听", module="tron_monitor")
        transport = Mock(spec=TelegramBotAPITransport)
        transport.telegram_bot_id = 456
        transport.get_me.return_value = TelegramBotIdentity(456, "TRON 订阅测试", None)
        sender = {"id": 123, "is_bot": False}
        chat = {"id": 123, "type": "private"}
        address_value = hex_to_address(RECIPIENT_HEX)
        for index, kind in enumerate(("transfer", "resource")):
            handle_update({
                "update_id": 2 * index + 1,
                "callback_query": {
                    "id": f"click-{kind}", "from": sender, "message": {"chat": chat},
                    "data": f"module:{button.pk}:tron_monitor:{kind}",
                },
            }, transport, bot)
            handle_update({
                "update_id": 2 * index + 2,
                "message": {"from": sender, "chat": chat, "text": address_value},
            }, transport, bot)

        subscription = TronSubscription.objects.select_related("address").get()
        observed_at = timezone.now() + timedelta(seconds=1)
        block = FakeTransferBlockProvider({**native_transfer(), "txID": "Ab" * 32}, observed_at)
        store = MemoryTronStore()
        self.assertEqual(scan_blocks(block, confirmations=0, batch_size=1, store=store)["notifications"], 1)
        apply_snapshot(subscription.address, TronSnapshot(
            balance_sun=0, resource_state={"energy_available": 20, "bandwidth_available": 100},
        ), checked_at=observed_at, store=store)
        apply_snapshot(subscription.address, TronSnapshot(
            balance_sun=0, resource_state={"energy_available": 18, "bandwidth_available": 100},
        ), checked_at=observed_at + timedelta(seconds=1), store=store)

        self.assertEqual(len(store.records("notifications")), 2)
        self.assertFalse(TronNotification.objects.exists())
        TronSubscription.objects.filter(pk=subscription.pk).update(remark="备用💡\n<b>钱包</b>")
        transport.send_message.reset_mock()
        delivery = TronNotificationDelivery(transport_factory=lambda token: transport, store=store)
        with patch.dict("os.environ", {"TRON_WORKFLOW_TEST_TOKEN": "456:synthetic-workflow-token"}):
            self.assertEqual(delivery.deliver_batch(stopping=lambda: False)["sent"], 2)
            self.assertEqual(delivery.deliver_batch(stopping=lambda: False)["sent"], 0)

        messages = transport.send_message.call_args_list
        self.assertEqual([call.args[0] for call in messages], [123, 123])
        text = messages[0].args[1]
        self.assertTrue(text.startswith("🟢 收入 TRX 提醒    +1 TRX\n\n地址备注：备用💡 <b>钱包</b>\n\n"))
        self.assertEqual(text.count("地址备注"), 1)
        self.assertIn(f"收款地址：{address_value}\n", text)
        self.assertIn("交易金额：+1 TRX\nUSDT余额：0 USDT\nTRX余额：0 TRX", text)
        snapshot_time = timezone.localtime(observed_at + timedelta(seconds=1))
        self.assertIn(f"余额快照：{snapshot_time:%Y-%m-%d %H:%M:%S}", text)
        self.assertNotIn("交易哈希", text)
        self.assertNotIn("备用", str(store.records("notifications")))
        self.assertEqual(messages[0].kwargs["reply_markup"], {"inline_keyboard": [[{
            "text": "🔍 查看交易详情", "url": "https://tronscan.org/#/transaction/" + "ab" * 32,
        }]]})
        # 表情符号在 UTF-16 中占两个单元，后续地址的范围仍须精确可复制。
        encoded = text.encode("utf-16-le")
        spans = [
            (item["type"], encoded[2 * item["offset"]:2 * (item["offset"] + item["length"])].decode("utf-16-le"))
            for item in messages[0].kwargs["entities"]
        ]
        self.assertIn(("bold", text.splitlines()[0]), spans)
        self.assertIn(("bold", "收款地址："), spans)
        self.assertIn(("code", address_value), spans)
        resource = messages[1].args[1]
        self.assertTrue(resource.startswith("🔴 能量减少提醒    -2\n\n地址备注：备用💡 <b>钱包</b>\n\n"))
        self.assertIn(f"监听地址：{address_value}", resource)
        self.assertIn(f"本次采样：{snapshot_time:%Y-%m-%d %H:%M:%S}", resource)
        self.assertIn("可用能量：20 → 18（-2）", resource)
        self.assertNotIn("可用带宽", resource)
        self.assertIn("USDT余额：0 USDT\nTRX余额：0 TRX", resource)
        self.assertEqual(messages[1].kwargs["reply_markup"], {"inline_keyboard": [[{
            "text": "🔍 查看地址详情", "url": f"https://tronscan.org/#/address/{address_value}",
        }]]})
        address_span, = [span for span in messages[1].kwargs["entities"] if span["type"] == "code"]
        offset = 2 * address_span["offset"]
        address_bytes = resource.encode("utf-16-le")[offset:offset + 2 * address_span["length"]]
        self.assertEqual(address_bytes.decode("utf-16-le"), address_value)


class TronSubscriptionConcurrencyTests(TransactionTestCase):
    def test_admin_delete_locks_address_before_collecting_subscriptions(self):
        bot = TelegramBot.objects.create(name="删除并发测试")
        user = TelegramUser.objects.create(telegram_id=123)
        collect = Collector.collect
        preview = TronAddressAdmin.get_deleted_objects
        mysql = connection.vendor == "mysql"

        def submit_subscription(address_id):
            try:
                with connections["default"].cursor() as cursor:
                    if mysql:
                        cursor.execute("SET SESSION innodb_lock_wait_timeout = 1")
                    else:
                        cursor.execute("PRAGMA busy_timeout = 100")
                TronSubscription.objects.create(bot=bot, telegram_bot_id=456, user=user, address_id=address_id)
            finally:
                connections.close_all()

        def try_concurrent_subscription(address_id):
            interleaved.append(address_id)
            future = executor.submit(submit_subscription, address_id)
            with self.assertRaises(OperationalError) as error:
                future.result(timeout=5)
            if mysql:
                self.assertEqual(error.exception.args[0], 1205)
            else:
                self.assertIn("locked", str(error.exception))

        def collect_with_competing_writer(collector, objects, *args, **kwargs):
            collect(collector, objects, *args, **kwargs)
            if type(collector) is Collector and getattr(objects, "model", None) is TronAddress:
                # 级联对象已收集。其他连接此时不能写入会逃过级联的新订阅。
                try_concurrent_subscription(address.pk)

        def preview_with_competing_writer(model_admin, objects, request):
            result = preview(model_admin, objects, request)
            # 单条后台删除在记录审计日志前已读取关联记录，写锁必须在这之前取得。
            try_concurrent_subscription(address.pk)
            return result

        admin_client = APIClient()
        admin_client.force_login(get_user_model().objects.create_superuser("address-admin"))
        interleaved = []
        with ThreadPoolExecutor(max_workers=1) as executor, patch.object(Collector, "collect", collect_with_competing_writer):
            address = TronAddress.objects.create(address=FIRST_ADDRESS)
            response = APIClient().delete(f"/api/tron/addresses/{address.pk}/")
            self.assertEqual(response.status_code, 204)
            self.assertEqual(interleaved, [address.pk])
            self.assertFalse(TronAddress.objects.filter(pk=address.pk).exists())

            address = TronAddress.objects.create(address=SECOND_ADDRESS)
            response = admin_client.post("/admin/botcore/tronaddress/", {
                "action": "delete_selected", "post": "yes", "_selected_action": str(address.pk),
            })
            self.assertEqual(response.status_code, 302)
            self.assertEqual(len(interleaved), 2)
            self.assertEqual(interleaved[-1], address.pk)
            self.assertFalse(TronAddress.objects.filter(pk=address.pk).exists())

        with ThreadPoolExecutor(max_workers=1) as executor, patch.object(
            TronAddressAdmin, "get_deleted_objects", preview_with_competing_writer,
        ):
            address = TronAddress.objects.create(address=FIRST_ADDRESS)
            response = admin_client.post(f"/admin/botcore/tronaddress/{address.pk}/delete/", {"post": "yes"})
            self.assertEqual(response.status_code, 302)
            self.assertEqual(len(interleaved), 3)
            self.assertEqual(interleaved[-1], address.pk)
            self.assertFalse(TronAddress.objects.filter(pk=address.pk).exists())

        self.assertFalse(TronSubscription.objects.exists())

    def test_two_concurrent_inputs_consume_one_draft_and_keep_address_limit(self):
        bot = TelegramBot.objects.create(name="订阅并发测试", telegram_id=456, enabled=True, welcome_enabled=False)
        user = TelegramUser.objects.create(telegram_id=123)
        button = TelegramBotButton.objects.create(bot=bot, text="地址监听", module="tron_monitor")
        for index in range(9):
            address = TronAddress.objects.create(address=hex_to_address(f"41{index:040x}"))
            TronSubscription.objects.create(bot=bot, telegram_bot_id=456, user=user, address=address)

        chat = {"id": 123, "type": "private"}
        sender = {"id": 123, "is_bot": False}
        transport = Mock(spec=TelegramBotAPITransport)
        transport.telegram_bot_id = 456
        handle_update({
            "update_id": 1,
            "callback_query": {
                "id": "transfer-click", "from": sender, "message": {"chat": chat},
                "data": f"module:{button.pk}:tron_monitor:transfer",
            },
        }, transport, bot)
        barrier = Barrier(2, timeout=10)

        def submit(update_id):
            transport = Mock(spec=TelegramBotAPITransport)
            transport.telegram_bot_id = 456
            value = hex_to_address(f"41{update_id + 10:040x}")
            update = {"update_id": update_id, "message": {"chat": chat, "from": sender, "text": value}}
            try:
                barrier.wait()
                for attempt in range(10):
                    try:
                        handle_update(update, transport, bot)
                        # 已确认回复的更新重放时可能返回零，按同一假传输记录的实际发送验证。
                        return transport.send_message.call_args_list
                    except OperationalError as error:
                        # SQLite 测试库可能先报告锁冲突，模拟轮询对同一更新的续跑。
                        if "locked" not in str(error) or attempt == 9:
                            raise
                        time.sleep(0.01)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            replies = [reply for calls in executor.map(submit, (2, 3)) for reply in calls]

        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0].kwargs["chat_id"], user.telegram_id)
        self.assertEqual(TronSubscription.objects.count(), 10)
        active_subscriptions = TronSubscription.objects.filter(transfer_started_at__isnull=False)
        self.assertEqual(active_subscriptions.count(), 1)
        self.assertIn(active_subscriptions.get().address.address, replies[0].kwargs["text"])
        self.assertFalse(TronSubscriptionDraft.objects.filter(
            bot=bot, telegram_bot_id=456, telegram_user_id=user.telegram_id,
        ).exists())
        self.assertCountEqual(
            TelegramUpdateReceipt.objects.filter(bot=bot, update_id__in=(2, 3)).values_list("pending_replies", flat=True),
            [[], []],
        )
