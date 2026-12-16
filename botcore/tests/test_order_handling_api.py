"""人工处理标记与实际交付、审核、入账保持独立。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from botcore.api.operator_access import COMMERCE_REVIEWER_GROUP, OPERATOR_GROUP
from botcore.commerce.auto_recharge import credit_confirmed_recharge
from botcore.commerce.models import ShopAccount, ShopLedgerEntry, ShopOrder, ShopProduct
from botcore.commerce.recharge_notifications import ShopRechargeNotification
from botcore.commerce.recharges import ShopRechargeRequest
from botcore.commerce.services import ShopOwner, credit_balance, place_order
from botcore.models import TelegramBot, TelegramUser
from botcore.tron.addresses import hex_to_address
from botcore.tron.confirmed_receipts import ConfirmedReceipt


def make_orders():
    bot = TelegramBot.objects.create(name="测试商城", telegram_id=101)
    user = TelegramUser.objects.create(telegram_id=102)
    owner = ShopOwner(bot.pk, bot.telegram_id, user.telegram_id)
    product = ShopProduct.objects.create(bot=bot, name="测试套餐", currency="TRX", price_sun=100, stock=3)
    credit_balance(owner, currency="TRX", amount_sun=500, reference=uuid4().hex)
    order = place_order(
        owner, product_id=product.pk, quantity=1, expected_product_name=product.name,
        expected_currency="TRX", expected_price_sun=100, request_id=uuid4(),
    )
    recharge = order.account.recharges.create(
        receiving_address=hex_to_address("ab" * 20), currency="TRX", requested_amount_sun=1_000_000,
        expected_amount_sun=1_000_100, expires_at=timezone.now() + timedelta(minutes=30),
    )
    return bot, order, recharge


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True, ALLOWED_HOSTS=["127.0.0.1"])
class OrderHandlingAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.bot, cls.order, cls.recharge = make_orders()
        cls.admin = get_user_model().objects.create_superuser("handling-admin")
        cls.reviewer = get_user_model().objects.create_user("handling-reviewer", is_staff=True)
        cls.reviewer.groups.add(Group.objects.get(name=COMMERCE_REVIEWER_GROUP))
        cls.shop_url = reverse("shop-order-handling", args=[cls.order.public_id])
        cls.recharge_url = reverse("shop-recharge-handling", args=[cls.recharge.order_number])
        cls.urls = (cls.shop_url, cls.recharge_url)
        cls.body = {"bot": cls.bot.pk, "handling_status": "processing", "handling_version": 0}

    def setUp(self):
        self.client = APIClient(HTTP_HOST="127.0.0.1")
        self.client.force_login(self.admin)

    def update(self, url, **changes):
        return self.client.patch(url, {**self.body, **changes}, format="json")

    def test_replay_conflicts_and_reopening_use_an_independent_version_per_order(self):
        self.assertEqual(self.shop_url, f"/api/commerce/orders/{self.order.public_id}/handling/")
        self.assertEqual(self.recharge_url, f"/api/commerce/recharges/{self.recharge.order_number}/handling/")
        for url, identifier in (
            (self.shop_url, {"public_id": str(self.order.public_id)}),
            (self.recharge_url, {"order_number": self.recharge.order_number}),
        ):
            with self.subTest(url=url):
                first = self.update(url)
                self.assertIn("no-store", first["Cache-Control"])
                self.assertEqual(first.json(), {**identifier, **self.body, "handling_version": 1})
                self.assertEqual(self.update(url).json(), first.json())
                self.assertEqual(self.update(url, handling_version=1).json(), first.json())
                self.assertEqual(self.update(url, handling_status="handled").status_code, 409)
                self.assertEqual(self.update(url, handling_version=2).status_code, 409)
                done = self.update(url, handling_status="handled", handling_version=1)
                self.assertEqual(done.json()["handling_version"], 2)
                reopened = self.update(url, handling_status="unhandled", handling_version=2)
                self.assertEqual(reopened.json()["handling_version"], 3)
                self.assertEqual(self.update(url).status_code, 409)

    @staticmethod
    def financial_state():
        return [list(model.objects.values()) for model in (
            ShopAccount, ShopProduct, ShopLedgerEntry, ShopRechargeNotification,
        )]

    def test_lists_details_and_center_preserve_transactions_before_and_after_delivery_and_credit(self):
        center = reverse("order-center")
        before = self.client.get(center, {"pending": "true"}).json()
        balances = self.financial_state()
        for url in self.urls:
            self.assertEqual(self.update(url, handling_status="handled").status_code, 200)
        after = self.client.get(center, {"pending": "true"}).json()
        self.assertEqual(after["summary"], before["summary"])
        self.assertEqual(after["results"], [
            {**row, "handling_status": "handled", "handling_version": 1} for row in before["results"]
        ])
        self.assertEqual(self.financial_state(), balances)
        delivered = self.client.post(
            reverse("shop-order-deliver", args=[self.order.public_id]), {"bot": self.bot.pk}, format="json",
        ).json()
        self.assertEqual((delivered["status"], delivered["handling_status"]), ("delivered", "handled"))
        credit_confirmed_recharge(ConfirmedReceipt(
            "ab" * 32, 0, 100, self.recharge.created_at + timedelta(minutes=1), "TRX", "",
            hex_to_address("cd" * 20), self.recharge.receiving_address, self.recharge.expected_amount_sun,
        ))
        balances = self.financial_state()
        for url, resource, key, status in (
            (self.shop_url, "shop-order", self.order.public_id, "delivered"),
            (self.recharge_url, "shop-recharge", self.recharge.order_number, "credited"),
        ):
            detail = reverse(f"{resource}-detail", args=[key])
            prior = self.client.get(detail).json()
            self.assertEqual((prior["status"], prior["handling_status"]), (status, "handled"))
            self.assertEqual(self.update(url, handling_version=1).status_code, 200)
            expected = {**prior, "handling_status": "processing", "handling_version": 2}
            self.assertEqual(self.client.get(detail).json(), expected)
            self.assertIsNotNone(expected.pop("ledger"))
            self.assertEqual(self.client.get(reverse(f"{resource}-list")).json()["results"], [expected])
        self.assertEqual(self.financial_state(), balances)

    def test_requires_exact_json_types_bound_bot_and_unmodified_financial_fields(self):
        other = TelegramBot.objects.create(name="其他机器人")
        for url in self.urls:
            for change in (
                {"bot": True}, {"bot": str(self.bot.pk)}, {"bot": 0}, {"handling_status": "paid"},
                {"handling_version": False}, {"handling_version": 0.0}, {"handling_version": "0"},
                {"handling_version": -1}, {"handling_version": 2**31}, {"handling_version": None},
                {"amount": 10}, {"status": "credited"}, {"delivered_at": None}, {"reviewed_by": 1},
            ):
                with self.subTest(url=url, change=change):
                    self.assertEqual(self.update(url, **change).status_code, 400)
            for field in self.body:
                data = self.body.copy()
                del data[field]
                self.assertEqual(self.client.patch(url, data, format="json").status_code, 400)
            self.assertEqual(self.client.patch(url, self.body, format="multipart").status_code, 415)
            self.assertEqual(self.update(url, bot=other.pk).status_code, 404)
            self.assertEqual(self.client.post(url, self.body, format="json").status_code, 405)
        for model in (ShopOrder, ShopRechargeRequest):
            self.assertEqual(model.objects.values_list("handling_status", "handling_version").get(), ("unhandled", 0))

    @override_settings(DEBUG=True, BOT_BACKOFFICE_REQUIRE_AUTH=False)
    def test_local_direct_access_requires_csrf_and_does_not_extend_to_forwarded_or_logged_in_users(self):
        client = APIClient(enforce_csrf_checks=True, HTTP_HOST="127.0.0.1")
        session = client.get(reverse("backoffice-session")).json()
        headers = {"HTTP_X_CSRFTOKEN": session["csrf_token"]}
        self.assertIn("commerce.orders.handle", session["capabilities"])
        self.assertIn("commerce.recharges.handle", session["capabilities"])
        for url in self.urls:
            self.assertEqual(client.patch(url, self.body, format="json").status_code, 403)
            self.assertEqual(client.patch(
                url, self.body, format="json", HTTP_X_FORWARDED_FOR="127.0.0.1", **headers,
            ).status_code, 401)
            self.assertEqual(client.patch(url, self.body, format="json", **headers).status_code, 200)
        operator = get_user_model().objects.create_user("handling-operator", is_staff=True)
        operator.groups.add(Group.objects.get(name=OPERATOR_GROUP))
        self.client.force_login(operator)
        for url in self.urls:
            self.assertEqual(self.update(url).status_code, 403)

    def test_reviewer_can_only_mark_recharges_including_historical_claims(self):
        self.client.logout()
        for url in self.urls:
            self.assertEqual(self.update(url).status_code, 401)
        self.client.force_login(self.reviewer)
        capabilities = self.client.get(reverse("backoffice-session")).json()["capabilities"]
        self.assertNotIn("commerce.orders.handle", capabilities)
        self.assertIn("commerce.recharges.handle", capabilities)
        self.assertEqual(self.update(self.shop_url).status_code, 403)
        self.assertEqual(self.update(self.recharge_url).status_code, 200)
        legacy = self.recharge.account.recharges.create(tx_id="cd" * 32, receiving_address=self.recharge.receiving_address)
        self.assertEqual(self.update(reverse("shop-recharge-handling", args=[legacy.order_number])).status_code, 200)
        legacy.refresh_from_db()
        self.assertEqual((legacy.handling_status, legacy.status, legacy.reviewed_at), ("processing", "pending", None))
        for member in (self.admin, self.reviewer):
            member.is_staff = False
            member.save(update_fields=["is_staff"])
            self.client.force_login(member)
            for url in self.urls:
                self.assertEqual(self.update(url).status_code, 403)

    def test_transaction_rechecks_role_and_rolls_back_failed_writes(self):
        self.client.force_login(self.reviewer)
        self.reviewer.groups.clear()
        with patch("botcore.api.operator_access.backoffice_user_capabilities", return_value={"commerce.recharges.handle"}):
            self.assertEqual(self.update(self.recharge_url).status_code, 403)
        self.client.force_login(self.admin)
        save = ShopOrder.save

        def interrupt(order, **kwargs):
            save(order, **kwargs)
            raise RuntimeError("提交失败")

        with patch.object(ShopOrder, "save", interrupt), self.assertRaisesMessage(RuntimeError, "提交失败"):
            self.update(self.shop_url)
        for model in (ShopOrder, ShopRechargeRequest):
            self.assertEqual(model.objects.get().handling_version, 0)


@override_settings(DEBUG=True, BOT_BACKOFFICE_REQUIRE_AUTH=False, ALLOWED_HOSTS=["127.0.0.1"])
class OrderHandlingConcurrencyTests(TransactionTestCase):
    def test_only_one_of_two_different_edits_at_the_same_version_can_commit(self):
        bot, order, recharge = make_orders()
        for record, url in (
            (order, reverse("shop-order-handling", args=[order.public_id])),
            (recharge, reverse("shop-recharge-handling", args=[recharge.order_number])),
        ):
            ready = Barrier(2, timeout=10)

            def edit(status):
                try:
                    client = APIClient(HTTP_HOST="127.0.0.1")
                    ready.wait()
                    response = client.patch(url, {
                        "bot": bot.pk, "handling_status": status, "handling_version": 0,
                    }, format="json")
                    return response.status_code, status
                finally:
                    connections.close_all()

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = dict(pool.map(edit, ("processing", "handled")))
            self.assertEqual(set(outcomes), {200, 409})
            record.refresh_from_db()
            self.assertEqual((record.handling_status, record.handling_version), (outcomes[200], 1))
