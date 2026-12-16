"""订单中心按授权范围合并商城与充值订单。"""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from botcore.api.operator_access import COMMERCE_REVIEWER_GROUP, OPERATOR_GROUP
from botcore.commerce.models import ShopAccount, ShopProduct
from botcore.models import TelegramBot, TelegramUser
from botcore.tron.addresses import hex_to_address


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True, ALLOWED_HOSTS=["127.0.0.1"])
class OrderCenterApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.url = reverse("order-center")
        cls.admin = get_user_model().objects.create_superuser("order-center-admin")
        cls.bot = TelegramBot.objects.create(name="测试商城", telegram_id=101)
        cls.account = ShopAccount.objects.create(
            bot=cls.bot, telegram_bot_id=cls.bot.telegram_id,
            user=TelegramUser.objects.create(telegram_id=9_007_199_254_740_993),
        )
        cls.product = ShopProduct.objects.create(bot=cls.bot, name="基础套餐", currency="USDT", price_sun=2**63 - 1)
        cls.order = cls.make_order()
        cls.address = hex_to_address("cd" * 20)
        cls.credit = cls.account.recharges.create(
            receiving_address=cls.address, tx_id="ab" * 32, redis_event_index=0,
            status="credited", amount_sun=9_007_199_254_740_995, currency="USDT",
            reviewed_by=cls.admin, reviewed_at=timezone.now(),
        )

    @classmethod
    def make_order(cls):
        return cls.account.orders.create(
            product=cls.product, product_name=cls.product.name, quantity=1, request_id=uuid4(),
            unit_price_sun=cls.product.price_sun, total_sun=cls.product.price_sun, currency="USDT",
        )

    def setUp(self):
        self.client = APIClient(HTTP_HOST="127.0.0.1")
        self.client.force_login(self.admin)

    def test_global_pagination_preserves_ties_list_fields_and_precise_totals(self):
        self.assertEqual(self.url, "/api/commerce/order-center/")
        with CaptureQueriesContext(connection) as small:
            self.client.get(self.url)
        self.make_order()
        for tx_id in ("ac" * 32, "ad" * 32):
            self.account.recharges.create(tx_id=tx_id, receiving_address=self.address)
        stamp = self.order.created_at
        self.account.orders.update(created_at=stamp)
        self.account.recharges.update(created_at=stamp)
        # 最小主键的充值单最新，剩余记录同一时刻，第二页横跨两种类型。
        self.account.recharges.filter(pk=self.credit.pk).update(created_at=stamp + timedelta(microseconds=1))
        shops = self.client.get(reverse("shop-order-list")).json()
        recharges = self.client.get(reverse("shop-recharge-list")).json()
        expected = [
            {"kind": "recharge", **recharges["results"][-1]},
            *({"kind": "shop", **row} for row in shops["results"]),
            *({"kind": "recharge", **row} for row in recharges["results"][:-1]),
        ]
        with CaptureQueriesContext(connection) as large:
            all_rows = self.client.get(self.url).json()
        self.assertEqual(len(large), len(small))
        self.assertEqual(all_rows["results"], expected)
        self.assertEqual(all_rows["summary"]["shop"]["amounts"]["USDT"], "18446744073709.551614")
        self.assertEqual(all_rows["summary"]["recharge"]["amounts"]["USDT"], "9007199254.740995")
        for page in (1, 2, 3):
            result = self.client.get(self.url, {"page": page, "page_size": 2}).json()
            self.assertEqual(result["count"], 5)
            self.assertEqual(result["results"], expected[2 * (page - 1):2 * page])
            self.assertEqual(result["summary"], {"shop": shops["summary"], "recharge": recharges["summary"]})
            self.assertEqual(bool(result["next"]), page < 3)
            self.assertEqual(bool(result["previous"]), page > 1)
        self.assertEqual(self.client.get(self.url, {"page": 4, "page_size": 2}).status_code, 404)

    def test_default_page_size_is_fifty_across_both_sources(self):
        for _ in range(48):
            self.make_order()
        first = self.client.get(self.url).json()
        self.assertEqual(len(first["results"]), 50)
        self.assertIsNone(first["next"])
        newest = self.make_order()
        first = self.client.get(self.url).json()
        second = self.client.get(self.url, {"page": 2}).json()
        self.assertEqual(first["count"], 51)
        self.assertEqual(first["results"][0]["public_id"], str(newest.public_id))
        self.assertEqual(len(first["results"]), 50)
        self.assertTrue(first["next"])
        self.assertEqual(len(second["results"]), 1)
        self.assertNotIn(second["results"][0], first["results"])
        self.assertIsNone(second["next"])

    def test_independent_order_lists_also_default_to_fifty(self):
        for i in range(50):
            self.make_order()
            self.account.recharges.create(tx_id=f"{i:064x}", receiving_address=self.address)
        for name in ("shop-order-list", "shop-recharge-list"):
            with self.subTest(name=name):
                url = reverse(name)
                first = self.client.get(url).json()
                self.assertEqual(first["count"], 51)
                self.assertEqual(len(first["results"]), 50)
                self.assertEqual(len(self.client.get(url, {"page": 2}).json()["results"]), 1)
                self.assertEqual(len(self.client.get(url, {"page_size": 10}).json()["results"]), 10)

    def test_common_filters_and_type_specific_search(self):
        midnight = datetime(2026, 12, 11, 16, tzinfo=UTC)
        self.account.orders.update(created_at=midnight)
        self.account.recharges.update(created_at=midnight + timedelta(days=1, microseconds=-1))
        filters = {
            "bot": self.bot.pk, "currency": "USDT", "created_from": "2026-12-12",
            "created_to": "2026-12-12", "search": str(self.account.user.telegram_id),
        }
        for changes, kinds in (
            ({}, ["recharge", "shop"]), ({"search": "基础"}, ["shop"]),
            ({"search": self.order.public_id.hex}, ["shop"]), ({"search": self.address}, ["recharge"]),
            ({"search": self.credit.tx_id.upper()}, ["recharge"]),
            ({"search": self.credit.order_number.lower()}, ["recharge"]),
            ({"created_from": "2026-12-13", "created_to": "2026-12-13"}, []),
            ({"bot": self.bot.pk + 1}, []), ({"currency": "TRX"}, []),
        ):
            with self.subTest(changes=changes):
                data = self.client.get(self.url, {**filters, **changes}).json()
                self.assertEqual([row["kind"] for row in data["results"]], kinds)
                self.assertEqual(data["count"], len(kinds))
                self.assertEqual(data["summary"]["shop"]["status_counts"]["paid"], kinds.count("shop"))
                self.assertEqual(data["summary"]["recharge"]["status_counts"]["credited"], kinds.count("recharge"))

    def test_pending_includes_legacy_and_unexpired_automatic_without_mutation(self):
        now = timezone.now()
        delivered = self.make_order()
        self.account.orders.filter(pk=delivered.pk).update(status="delivered", delivered_at=now)
        self.account.recharges.create(tx_id="ef" * 32, receiving_address=self.address)
        for amount in (1_000_100, 1_000_200):
            automatic = self.account.recharges.create(
                currency="TRX", receiving_address=self.address, requested_amount_sun=1_000_000,
                expected_amount_sun=amount, expires_at=now + timedelta(hours=1),
            )
        self.account.recharges.filter(pk=automatic.pk).update(
            created_at=now - timedelta(hours=2), expires_at=now - timedelta(hours=1),
        )
        all_rows = self.client.get(self.url, {"pending": "false"}).json()
        self.assertEqual(all_rows["count"], 6)
        self.assertEqual(all_rows["summary"]["recharge"]["status_counts"]["expired"], 1)
        pending = self.client.get(self.url, {"pending": "true"}).json()
        self.assertCountEqual([row.get("display_status", row["status"]) for row in pending["results"]], [
            "paid", "待审核", "待到账",
        ])
        self.assertEqual(pending["summary"]["shop"]["status_counts"], {"paid": 1, "delivered": 0})
        self.assertEqual(pending["summary"]["recharge"]["amounts"], {"USDT": "0", "TRX": "0"})
        automatic.refresh_from_db()
        self.assertEqual(automatic.status, "pending")

    def test_rejects_invalid_or_repeated_filters_and_writes(self):
        for query in (
            {"pending": "invalid"}, {"pending": ["true", "false"]}, {"bot": [1, 2]}, {"currency": "BTC"},
            {"created_from": "2026-11-31"}, {"created_from": "2026-12-13", "created_to": "2026-12-12"},
        ):
            with self.subTest(query=query):
                self.assertEqual(self.client.get(self.url, query).status_code, 400)
        self.assertEqual(self.client.post(self.url, {}, format="json").status_code, 405)

    def test_reviewer_only_sees_recharges_and_other_roles_cannot_read(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 401)
        staff = get_user_model().objects.create_user("center-staff", is_staff=True)
        staff.groups.add(Group.objects.get(name=OPERATOR_GROUP))
        self.client.force_login(staff)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        staff.groups.add(Group.objects.get(name=COMMERCE_REVIEWER_GROUP))
        with CaptureQueriesContext(connection) as queries:
            result = self.client.get(self.url).json()
        self.assertFalse(any(self.order._meta.db_table in query["sql"] for query in queries))
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["results"][0]["kind"], "recharge")
        self.assertIsNone(result["summary"]["shop"])
        self.assertEqual(result["summary"]["recharge"]["status_counts"]["credited"], 1)
        self.assertEqual(self.client.get(self.url, {"search": self.order.public_id.hex}).json()["count"], 0)

    def test_shop_only_capability_skips_recharge_queries_and_totals(self):
        # 当前内置角色没有单独的商城读取授权，直接模拟只授予这一项能力的会话。
        with patch("botcore.api.operator_access.backoffice_user_capabilities", return_value=frozenset({
            "commerce.orders.read",
        })), CaptureQueriesContext(connection) as queries:
            result = self.client.get(self.url).json()
        self.assertFalse(any(self.credit._meta.db_table in query["sql"] for query in queries))
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["results"][0]["kind"], "shop")
        self.assertEqual(result["summary"]["shop"]["status_counts"]["paid"], 1)
        self.assertIsNone(result["summary"]["recharge"])

    @override_settings(DEBUG=True, BOT_BACKOFFICE_REQUIRE_AUTH=False)
    def test_direct_local_console_reads_both_types(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertCountEqual([row["kind"] for row in response.json()["results"]], ["shop", "recharge"])
        self.assertEqual(self.client.get(self.url, HTTP_X_FORWARDED_FOR="127.0.0.1").status_code, 401)
