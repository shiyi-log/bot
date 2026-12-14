"""后台按机器人核查自动充值、历史申请和收款配置。"""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from botcore.api.operator_access import COMMERCE_REVIEWER_GROUP, OPERATOR_GROUP
from botcore.commerce.auto_recharge import create_recharge_order
from botcore.commerce.models import ShopAccount, ShopLedgerEntry
from botcore.commerce.recharge_notifications import enqueue_recharge_notification
from botcore.commerce.recharges import ShopReceivingAddress, ShopRechargeRequest
from botcore.commerce.services import ShopOwner
from botcore.models import OperationLog, TelegramBot, TelegramUser
from botcore.tron.addresses import hex_to_address


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True, ALLOWED_HOSTS=["127.0.0.1"])
class RechargeApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("recharge-admin")
        cls.reviewer = get_user_model().objects.create_user("recharge-reviewer", is_staff=True)
        cls.reviewer.groups.add(Group.objects.get(name=COMMERCE_REVIEWER_GROUP))
        cls.bot = TelegramBot.objects.create(name="测试商城", enabled=True, telegram_id=9_007_199_254_740_993)
        cls.other = TelegramBot.objects.create(name="测试商城", telegram_id=102)
        cls.user = TelegramUser.objects.create(telegram_id=9_007_199_254_740_995)
        cls.owner = ShopOwner(cls.bot.pk, cls.bot.telegram_id, cls.user.telegram_id)
        cls.address = hex_to_address("ab" * 20)
        cls.alternate = hex_to_address("cd" * 20)
        cls.update = {
            "telegram_bot_id": str(cls.bot.telegram_id), "address": cls.address, "enabled": True,
            "previous_address": "", "previous_enabled": False,
        }
        cls.settings_url = reverse("shop-recharge-address", args=[cls.bot.pk])
        cls.bots_url = reverse("shop-recharge-bots")
        cls.collection = reverse("shop-recharge-list")

    def setUp(self):
        self.client = APIClient(HTTP_HOST="127.0.0.1")
        self.client.force_login(self.admin)

    def put(self, **changes):
        return self.client.put(self.settings_url, {**self.update, **changes}, format="json")

    def test_queries_require_staff_reviewer_or_staff_admin_and_configuration_requires_staff_admin(self):
        self.client.logout()
        with override_settings(DEBUG=True, BOT_BACKOFFICE_REQUIRE_AUTH=False):
            for url in (self.bots_url, self.collection, self.settings_url):
                self.assertEqual(self.client.get(url).status_code, 401)
            self.assertEqual(self.put().status_code, 401)
        operator = get_user_model().objects.create_user("operator", is_staff=True)
        operator.groups.add(Group.objects.get(name=OPERATOR_GROUP))
        nonstaff = get_user_model().objects.create_user("nonstaff", is_superuser=True)
        for member in (operator, nonstaff, self.reviewer):
            self.client.force_login(member)
            self.assertEqual(self.client.get(self.settings_url).status_code, 403)
            self.assertEqual(self.put().status_code, 403)
            for url in (self.collection, self.bots_url):
                self.assertEqual(self.client.get(url).status_code, 200 if member == self.reviewer else 403)
        self.reviewer.groups.clear()
        self.assertEqual(self.client.get(self.collection).status_code, 403)
        self.assertFalse(ShopReceivingAddress.objects.exists())

    def test_bot_choices_show_minimal_fields_and_exact_identity_beyond_first_page(self):
        self.client.force_login(self.reviewer)
        response = self.client.get(self.bots_url, {"search": "测试", "page_size": 1}).json()
        self.assertEqual(response["count"], 2)
        self.assertEqual(response["results"], [{
            "id": self.bot.pk, "name": self.bot.name, "telegram_bot_id": str(self.bot.telegram_id),
        }])
        self.assertEqual(self.client.get(self.bots_url, {"id": self.other.pk}).json()["results"][0]["id"], self.other.pk)
        self.assertEqual(self.client.get(self.bots_url, {"id": -1}).status_code, 400)

    def test_change_replay_stale_and_rotated_identity_keep_order_snapshot(self):
        empty = self.client.get(self.settings_url).json()
        self.assertEqual(empty, {
            "bot": self.bot.pk, "telegram_bot_id": str(self.bot.telegram_id), "address": "", "enabled": False,
        })
        for _ in range(2):
            self.assertEqual(self.put().json(), {**empty, "address": self.address, "enabled": True})
        order = create_recharge_order(self.owner, currency="USDT", amount_text="5.00", expected_address=self.address)
        self.assertEqual(self.put(address=self.alternate).status_code, 409)
        self.assertEqual(self.put(
            address=self.alternate, previous_address=self.address, previous_enabled=True, enabled=False,
        ).status_code, 200)
        self.assertEqual(self.put().status_code, 409)
        self.assertEqual(self.client.get(self.settings_url).json(), {**empty, "address": self.alternate})
        self.assertEqual(list(LogEntry.objects.order_by("pk").values_list("action_flag", flat=True)), [ADDITION, CHANGE])
        self.assertEqual(OperationLog.objects.filter(resource="settings", action="update_settings").count(), 5)
        TelegramBot.objects.filter(pk=self.bot.pk).update(telegram_id=103)
        self.assertEqual(self.put().status_code, 409)
        self.assertEqual(self.client.get(self.settings_url).json(), {**empty, "telegram_bot_id": "103"})
        order.refresh_from_db()
        self.assertEqual(order.receiving_address, self.address)
        self.assertEqual(ShopReceivingAddress.objects.get().address, self.alternate)
        self.assertEqual(self.client.get(self.collection).json()["results"][0]["telegram_bot_id"], str(self.bot.telegram_id))

    def test_address_rejects_invalid_duplicate_unauthenticated_and_stale_operator(self):
        client = APIClient(enforce_csrf_checks=True, HTTP_HOST="127.0.0.1")
        client.force_login(self.admin)
        self.assertEqual(client.put(self.settings_url, self.update, format="json").status_code, 403)
        for changes in (
            {"address": "T" * 34}, {"telegram_bot_id": self.bot.telegram_id}, {"enabled": "false"},
            {"previous_enabled": 0}, {"address": ""}, {"bot": self.other.pk},
        ):
            self.assertEqual(self.put(**changes).status_code, 400)
        with patch("botcore.services.recharge_addresses.get_user_model") as users:
            users.return_value.objects.select_for_update.return_value.filter.return_value.exists.return_value = False
            self.assertEqual(self.put().status_code, 403)
        self.assertFalse(ShopReceivingAddress.objects.exists())
        ShopReceivingAddress.objects.create(bot=self.other, telegram_bot_id=self.other.telegram_id, address=self.address)
        self.assertEqual(self.put().status_code, 409)
        self.assertFalse(LogEntry.objects.exists())
        self.assertFalse(ShopReceivingAddress.objects.filter(bot=self.bot).exists())

    def test_address_change_rolls_back_when_admin_audit_fails(self):
        self.assertEqual(self.put().status_code, 200)
        with patch.object(LogEntry.objects, "log_actions", side_effect=RuntimeError("写入审计失败")):
            with self.assertRaisesMessage(RuntimeError, "写入审计失败"):
                self.put(address=self.alternate, previous_address=self.address, previous_enabled=True)
        self.assertEqual(ShopReceivingAddress.objects.get().address, self.address)
        self.assertEqual(LogEntry.objects.count(), 1)

    def test_automatic_receipt_and_outbox_are_read_only_and_preserve_full_precision(self):
        self.assertEqual(self.put().status_code, 200)
        order = create_recharge_order(self.owner, currency="USDT", amount_text="5.12", expected_address=self.address)
        now = timezone.now()
        order.status = "credited"
        order.amount_sun = order.expected_amount_sun
        order.tx_id = "ab" * 32
        order.redis_event_index = 0
        order.block_number = 9_007_199_254_740_993
        order.credited_at = order.block_timestamp = now
        order.save()
        notice = enqueue_recharge_notification(order, balance_sun=9_007_199_254_740_995)
        detail = reverse("shop-recharge-detail", args=[order.order_number])
        self.client.force_login(self.reviewer)
        row = self.client.get(detail).json()
        self.assertEqual(row["telegram_user_id"], str(self.user.telegram_id))
        self.assertEqual(row["requested_amount"], "5.12")
        self.assertEqual(row["amount"], row["expected_amount"])
        self.assertEqual(row["event_index"], 0)
        self.assertEqual(row["block_number"], str(order.block_number))
        self.assertEqual(row["notification"]["balance"], "9007199254.740995")
        self.assertNotIn("lease_id", row["notification"])
        for search in (order.tx_id.upper(), self.user.telegram_id, order.order_number.lower(), self.address):
            query = {"bot": self.bot.pk, "search": search, "currency": "USDT", "status": "credited"}
            self.assertEqual(self.client.get(self.collection, query).json()["results"], [row])
        self.assertEqual(self.client.get(detail, {"bot": self.other.pk}).status_code, 404)
        self.assertEqual(self.client.get(self.collection, {"bot": self.other.pk}).json()["count"], 0)
        notice.status = "sent"
        notice.sent_at = now
        notice.save()
        self.assertIsNone(self.client.get(detail).json()["notification"]["next_attempt_at"])
        for method in (self.client.patch, self.client.delete, self.client.put, self.client.post):
            self.assertEqual(method(detail, {"status": "pending"}, format="json").status_code, 405)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_effective_expiry_and_historical_claims_without_mutating_on_read(self):
        self.assertEqual(self.put().status_code, 200)
        with patch("django.utils.timezone.now", return_value=timezone.now() - timedelta(hours=1)):
            order = create_recharge_order(self.owner, currency="TRX", amount_text="1", expected_address=self.address)
        legacy = ShopRechargeRequest.objects.create(
            account=ShopAccount.objects.get(), tx_id="cd" * 32, receiving_address=self.address,
        )
        for status, expected, label in (("pending", legacy, "待审核"), ("expired", order, "已过期")):
            row, = self.client.get(self.collection, {"status": status}).json()["results"]
            self.assertEqual((row["status"], row["display_status"], row["order_number"]), (status, label, expected.order_number))
            self.assertEqual(row["is_automatic"], expected == order)
            self.assertIsNone(row["notification"])
            self.assertIsNone(row["amount"])
        for query in ({"currency": "TRC10"}, {"status": "paid"}, {"bot": "invalid"}):
            self.assertEqual(self.client.get(self.collection, query).status_code, 400)
        order.refresh_from_db()
        self.assertEqual(order.status, "pending")
