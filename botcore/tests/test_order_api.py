"""验证后台查询和人工交付使用快照、现有权限与记账结果。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient

from botcore.api.operator_access import COMMERCE_REVIEWER_GROUP, OPERATOR_GROUP
from botcore.commerce.models import ShopAccount, ShopLedgerEntry, ShopOrder, ShopProduct
from botcore.commerce.services import ShopOwner, credit_balance, place_order, shop_summary
from botcore.models import TelegramBot, TelegramUser


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True, ALLOWED_HOSTS=["127.0.0.1"])
class ShopOrderAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("order-admin")
        cls.bot = TelegramBot.objects.create(name="订单商城")
        cls.other_bot = TelegramBot.objects.create(name="其他商城")
        user = TelegramUser.objects.create(telegram_id=9_007_199_254_740_993)
        cls.owner = ShopOwner(cls.bot.pk, 9_007_199_254_740_995, user.telegram_id)
        cls.order = cls.make_order(cls.owner, "基础套餐")
        cls.collection = reverse("shop-order-list")
        cls.detail = reverse("shop-order-detail", args=[cls.order.public_id])
        cls.delivery = reverse("shop-order-deliver", args=[cls.order.public_id])

    @staticmethod
    def make_order(owner, name):
        product = ShopProduct.objects.create(
            bot_id=owner.bot_id, name=name, currency="USDT", price_sun=9_007_199_254_740_993, stock=3,
        )
        credit_balance(owner, currency="USDT", amount_sun=2 * product.price_sun + 1, reference=uuid4().hex)
        return place_order(
            owner, product_id=product.pk, quantity=2, expected_product_name=name,
            expected_currency="USDT", expected_price_sun=product.price_sun, request_id=uuid4(),
        )

    def setUp(self):
        self.client = APIClient(HTTP_HOST="127.0.0.1")
        self.client.force_login(self.admin)

    @override_settings(DEBUG=True, BOT_BACKOFFICE_REQUIRE_AUTH=False)
    def test_local_order_read_is_separate_from_delivery_and_other_accounts(self):
        self.client.logout()
        session = self.client.get(reverse("backoffice-session")).json()
        self.assertTrue(session["local_access"])
        self.assertIn("commerce.orders.read", session["capabilities"])
        self.assertNotIn("commerce.orders", session["capabilities"])
        result = self.client.get(self.collection, {"bot": self.bot.pk, "search": self.order.public_id.hex}).json()
        self.assertEqual(result["summary"]["status_counts"], {"paid": 1, "delivered": 0})
        self.assertEqual(result["results"][0]["public_id"], str(self.order.public_id))
        self.assertEqual(self.client.get(self.detail).json()["ledger"]["amount"], "-18014398509.481986")
        self.assertEqual(self.client.post(self.delivery, {"bot": self.bot.pk}, format="json").status_code, 401)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ShopOrder.Status.PAID)
        for headers in ({"HTTP_X_FORWARDED_FOR": "127.0.0.1"}, {"REMOTE_ADDR": "192.0.2.1"}):
            for url in (self.collection, self.detail):
                self.assertEqual(self.client.get(url, **headers).status_code, 401)
        self.client.force_login(get_user_model().objects.create_user("local-staff", is_staff=True))
        self.assertEqual(self.client.get(self.collection).status_code, 403)
        self.assertEqual(self.client.get(self.detail).status_code, 403)

    def test_formal_order_access_requires_an_authenticated_staff_superuser(self):
        self.client.logout()
        with override_settings(DEBUG=True):
            session = self.client.get(reverse("backoffice-session")).json()
            self.assertFalse(session["local_access"])
            self.assertNotIn("commerce.orders.read", session["capabilities"])
            self.assertNotIn("commerce.orders", session["capabilities"])
            self.assertEqual(self.client.get(self.collection).status_code, 401)
            self.assertEqual(self.client.get(self.detail).status_code, 401)
            self.assertEqual(self.client.post(self.delivery, {"bot": self.bot.pk}, format="json").status_code, 401)

        operator = get_user_model().objects.create_user("operator-reviewer", is_staff=True)
        for name in (COMMERCE_REVIEWER_GROUP, OPERATOR_GROUP):
            group, _ = Group.objects.get_or_create(name=name)
            operator.groups.add(group)
        nonstaff = get_user_model().objects.create_user("nonstaff", is_superuser=True)
        for user in (operator, nonstaff):
            self.client.force_login(user)
            capabilities = self.client.get(reverse("backoffice-session")).json()["capabilities"]
            self.assertNotIn("commerce.orders", capabilities)
            self.assertNotIn("commerce.orders.read", capabilities)
            self.assertEqual(self.client.get(self.collection).status_code, 403)
            self.assertEqual(self.client.get(self.detail).status_code, 403)
            self.assertEqual(self.client.post(self.delivery, {"bot": self.bot.pk}, format="json").status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ShopOrder.Status.PAID)

    def test_list_and_detail_preserve_checkout_snapshot_and_full_precision(self):
        capabilities = self.client.get(reverse("backoffice-session")).json()["capabilities"]
        self.assertIn("commerce.orders", capabilities)
        self.assertIn("commerce.orders.read", capabilities)
        ShopProduct.objects.update(name="商品改名", price_sun=1)
        TelegramBot.objects.filter(pk=self.bot.pk).update(telegram_id=123)
        response = self.client.get(self.detail)
        self.assertIn("no-store", response["Cache-Control"])
        order = response.json()
        ledger = order.pop("ledger")
        self.assertEqual(ledger, {
            "amount": "-18014398509.481986", "currency": "USDT", "created_at": ledger["created_at"],
        })
        self.assertEqual(datetime.fromisoformat(ledger["created_at"]), self.order.ledger_entry.created_at)
        self.assertEqual(order, {
            "public_id": str(self.order.public_id), "bot": self.bot.pk, "bot_name": "订单商城",
            "telegram_bot_id": "9007199254740995", "telegram_user_id": "9007199254740993",
            "product_name": "基础套餐", "quantity": 2, "currency": "USDT",
            "unit_price": "9007199254.740993", "total": "18014398509.481986",
            "payment_channel": "balance", "status": "paid",
            "handling_status": "unhandled", "handling_version": 0,
            "created_at": order["created_at"], "delivered_at": None,
        })
        self.assertTrue(order["created_at"])
        self.assertEqual(self.client.get(self.collection).json()["results"], [order])

    def test_detail_omits_missing_or_inconsistent_debit(self):
        account = ShopAccount.objects.create(
            bot=self.other_bot, telegram_bot_id=456, user=self.order.account.user,
        )
        entries = ShopLedgerEntry.objects.filter(order=self.order)
        for changed in (
            {"account_id": account.pk}, {"currency": "TRX"}, {"amount_sun": -1}, {"reference": uuid4().hex},
        ):
            with self.subTest(changed=changed):
                entries.update(**changed)
                self.assertIsNone(self.client.get(self.detail).json()["ledger"])
                entries.update(**{key: getattr(self.order.ledger_entry, key) for key in changed})
        entries.delete()
        self.assertIsNone(self.client.get(self.detail).json()["ledger"])

    def test_shanghai_day_range_and_filtered_summary_include_every_page_and_delivery(self):
        midnight = datetime(2026, 12, 11, 16, tzinfo=UTC)
        day = {"created_from": "2026-12-12", "created_to": "2026-12-12"}
        ShopOrder.objects.filter(pk=self.order.pk).update(created_at=midnight - timedelta(microseconds=1))
        with CaptureQueriesContext(connection) as single:
            self.client.get(self.collection)
        for offset, amount, currency, status in (
            (timedelta(), 2**63 - 1, "TRX", "paid"),
            (timedelta(hours=5), 2**63 - 1, "TRX", "paid"),
            (timedelta(hours=9), 1, "USDT", "paid"),
            (timedelta(days=1, microseconds=-1), 5, "TRX", "delivered"),
            (timedelta(days=1), 1, "TRX", "paid"),
        ):
            order = ShopOrder.objects.create(
                account=self.order.account, product=self.order.product, product_name="订单快照", quantity=1,
                request_id=uuid4(), unit_price_sun=amount, total_sun=amount, currency=currency, status=status,
                delivered_at=midnight + offset if status == "delivered" else None,
            )
            ShopOrder.objects.filter(pk=order.pk).update(created_at=midnight + offset)
        with CaptureQueriesContext(connection) as many:
            all_orders = self.client.get(self.collection, day).json()
        self.assertEqual(len(many), len(single))
        self.assertEqual(all_orders["count"], 4)
        self.assertEqual(all_orders["summary"], {
            "status_counts": {"paid": 3, "delivered": 1},
            "amounts": {"TRX": "18446744073709.551619", "USDT": "0.000001"},
        })
        second = self.client.get(self.collection, {**day, "currency": "TRX", "page_size": 1, "page": 2}).json()
        self.assertEqual(second["count"], 3)
        self.assertEqual(len(second["results"]), 1)
        self.assertEqual(second["summary"], {
            "status_counts": {"paid": 2, "delivered": 1},
            "amounts": {"TRX": "18446744073709.551619", "USDT": "0"},
        })
        empty = self.client.get(self.collection, {**day, "search": "基础"}).json()
        self.assertEqual(empty["summary"], {
            "status_counts": {"paid": 0, "delivered": 0}, "amounts": {"TRX": "0", "USDT": "0"},
        })
        self.assertEqual(self.client.get(self.collection, {"created_to": "2026-12-11"}).json()["count"], 1)
        self.assertEqual(self.client.get(self.collection, {"created_from": "2026-12-13"}).json()["count"], 1)

    def test_invalid_dates_and_currency_are_rejected(self):
        for query in (
            {"created_from": "2026-02-29"}, {"created_to": "2026-1-2"}, {"created_to": "20261214"},
            {"created_from": "2026-12-14", "created_to": "2026-12-13"}, {"currency": "BTC"},
            {"created_from": ""}, {"created_to": ["2026-12-13", "2026-12-14"]},
        ):
            with self.subTest(query=query):
                self.assertEqual(self.client.get(self.collection, query).status_code, 400)

    def test_pagination_search_and_filtering(self):
        other = TelegramUser.objects.create(telegram_id=123)
        newest = self.make_order(ShopOwner(self.other_bot.pk, 456, other.telegram_id), "升级套餐")
        for query in (
            {"search": self.order.public_id.hex}, {"search": str(self.order.public_id)},
            {"search": "基础"}, {"search": str(self.owner.telegram_user_id)},
            {"bot": self.bot.pk, "search": "套餐", "status": "paid"},
        ):
            with self.subTest(query=query):
                data = self.client.get(self.collection, query).json()
                self.assertEqual(data["count"], 1)
                self.assertEqual(data["results"][0]["public_id"], str(self.order.public_id))
        page = self.client.get(self.collection, {"page_size": 1}).json()
        self.assertEqual(page["count"], 2)
        self.assertIsNotNone(page["next"])
        self.assertEqual(page["results"][0]["public_id"], str(newest.public_id))
        for search in ("900719925474099", "9" * 30):
            self.assertEqual(self.client.get(self.collection, {"search": search}).json()["count"], 0)
        for query in ({"bot": 0}, {"status": "unknown"}):
            self.assertEqual(self.client.get(self.collection, query).status_code, 400)

    def test_only_explicit_confirmation_of_the_matching_order_is_allowed(self):
        for data in ({}, {"bot": True}, {"bot": str(self.bot.pk)}, {"bot": self.bot.pk, "quantity": 1}):
            self.assertEqual(self.client.post(self.delivery, data, format="json").status_code, 400)
        self.assertEqual(self.client.post(self.delivery, {"bot": self.other_bot.pk}, format="json").status_code, 404)
        self.assertEqual(self.client.get(reverse("shop-order-detail", args=[uuid4()])).status_code, 404)
        self.assertEqual(self.client.post(self.collection, {}, format="json").status_code, 405)
        self.assertEqual(self.client.patch(self.detail, {"status": "delivered"}, format="json").status_code, 405)
        self.assertEqual(self.client.delete(self.detail).status_code, 405)
        self.order.refresh_from_db()
        self.assertIsNone(self.order.delivered_at)

    def test_delivery_rechecks_permission_inside_the_transaction(self):
        # 模拟已通过请求鉴权、刚进入交付事务时管理员账号被停用。
        self.client.force_authenticate(user=self.admin)
        get_user_model().objects.filter(pk=self.admin.pk).update(is_active=False)
        self.assertEqual(self.client.post(self.delivery, {"bot": self.bot.pk}, format="json").status_code, 403)
        self.order.refresh_from_db()
        self.assertIsNone(self.order.delivered_at)

    def test_csrf_and_delivery_replay_preserve_first_time_balance_stock_and_ledger(self):
        client = APIClient(enforce_csrf_checks=True, HTTP_HOST="127.0.0.1")
        client.force_login(self.admin)
        data = {"bot": self.bot.pk}
        self.assertEqual(client.post(self.delivery, data, format="json").status_code, 403)
        self.order.refresh_from_db()
        self.assertIsNone(self.order.delivered_at)
        token = client.get(reverse("backoffice-session")).json()["csrf_token"]
        result = client.post(self.delivery, data, format="json", HTTP_X_CSRFTOKEN=token).json()
        self.assertEqual(result["status"], "delivered")
        self.assertTrue(result["delivered_at"])
        self.assertEqual(client.post(self.delivery, data, format="json", HTTP_X_CSRFTOKEN=token).json(), result)
        self.assertEqual(result.pop("ledger")["amount"], "-18014398509.481986")
        self.assertEqual(client.get(self.collection, {"status": "delivered"}).json()["results"], [result])
        self.assertEqual(client.get(self.collection, {"status": "paid"}).json()["count"], 0)
        self.assertEqual(shop_summary(self.owner).usdt_balance_sun, 1)
        self.assertEqual(ShopProduct.objects.get().stock, 1)
        self.assertEqual(ShopLedgerEntry.objects.count(), 2)
