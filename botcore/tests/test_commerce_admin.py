from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import sleep
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.db import OperationalError, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from botcore.api.operator_access import BACKOFFICE_ROLE_PERMISSIONS, COMMERCE_REVIEWER_GROUP
from botcore.commerce.models import ShopAccount, ShopLedgerEntry, ShopOrder, ShopProduct
from botcore.commerce.recharges import (
    RechargeError,
    ShopReceivingAddress,
    ShopRechargeRequest,
    confirm_recharge,
    reject_recharge,
)
from botcore.commerce.services import ShopOwner, shop_summary
from botcore.models import TelegramBot, TelegramUser, TronTransferEvent
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address
from botcore.tron.redis_store import TronRedisUnavailable


SENDER = hex_to_address("41" + "00" * 20)
RECIPIENT = hex_to_address("41" + "00" * 19 + "01")
OTHER_RECIPIENT = hex_to_address("41" + "00" * 19 + "02")
TX_ID = "ab" * 32


@override_settings(TRON_REDIS_URL="")
class CommerceAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.operator = get_user_model().objects.create_superuser(username="shop-operator")
        cls.staff = get_user_model().objects.create_user(username="shop-staff", is_staff=True)
        cls.staff.user_permissions.add(*Permission.objects.filter(content_type__app_label="botcore"))
        cls.reviewer = get_user_model().objects.create_user(username="shop-reviewer", is_staff=True)
        cls.reviewer_group, _ = Group.objects.get_or_create(name=COMMERCE_REVIEWER_GROUP)
        cls.reviewer.groups.add(cls.reviewer_group)
        cls.bot = TelegramBot.objects.create(name="商城", telegram_id=10001)
        user = TelegramUser.objects.create(telegram_id=20002)
        cls.account = ShopAccount.objects.create(bot=cls.bot, telegram_bot_id=10001, user=user)
        cls.recharge = ShopRechargeRequest.objects.create(
            account=cls.account, tx_id=TX_ID, receiving_address=RECIPIENT,
        )
        cls.event = TronTransferEvent.objects.create(
            tx_id=TX_ID, event_index=4, block_number=100,
            currency="TRX", from_address=SENDER, to_address=RECIPIENT, amount_sun=1_200_000,
        )
        TronTransferEvent.objects.create(
            tx_id=TX_ID, event_index=5, block_number=100,
            currency="TRX", from_address=SENDER, to_address=OTHER_RECIPIENT, amount_sun=9_000_000,
        )

    def setUp(self):
        self.review_url = reverse("admin:botcore_shoprechargerequest_review", args=[self.recharge.pk])
        self.detail_url = reverse("admin:botcore_shoprechargerequest_change", args=[self.recharge.pk])

    def test_staff_model_permissions_do_not_grant_shop_access(self):
        self.client.force_login(self.staff)
        for url in (
            reverse("admin:botcore_shopproduct_add"),
            reverse("admin:botcore_shopreceivingaddress_add"),
            reverse("admin:botcore_shopaccount_changelist"),
            reverse("admin:botcore_shoporder_changelist"),
            reverse("admin:botcore_shopledgerentry_changelist"),
            self.detail_url,
            self.review_url,
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(self.review_url, {"decision": "reject"}).status_code, 403)

    def test_reviewer_admin_access_is_limited_to_reading_and_reviewing_recharges(self):
        self.client.force_login(self.reviewer)
        index = self.client.get(reverse("admin:index"))
        self.assertEqual(index.status_code, 200)
        self.assertEqual(
            [model["object_name"] for app in index.context["app_list"] for model in app["models"]],
            ["ShopRechargeRequest"],
        )
        self.assertContains(self.client.get(reverse("admin:botcore_shoprechargerequest_changelist")), TX_ID)
        self.assertContains(self.client.get(self.detail_url), TX_ID)
        review = self.client.get(self.review_url)
        self.assertContains(review, "索引 4")
        self.assertNotContains(review, "索引 5")
        for url in (
            reverse("admin:botcore_shopaccount_change", args=[self.account.pk]),
            reverse("admin:botcore_shopproduct_changelist"),
            reverse("admin:botcore_shopreceivingaddress_changelist"),
            reverse("admin:botcore_shoporder_changelist"),
            reverse("admin:botcore_shopledgerentry_changelist"),
            reverse("admin:botcore_trontransferevent_changelist"),
            reverse("admin:botcore_telegrambot_changelist"),
            reverse("admin:auth_user_changelist"),
            reverse("admin:auth_group_changelist"),
            reverse("admin:botcore_shoprechargerequest_add"),
            reverse("admin:botcore_shoprechargerequest_delete", args=[self.recharge.pk]),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)
                self.assertEqual(self.client.post(url, {"amount_sun": "9000000"}).status_code, 403)
        self.assertEqual(self.client.post(self.detail_url, {"amount_sun": "9000000"}).status_code, 403)
        self.recharge.refresh_from_db()
        self.assertEqual(self.recharge.status, ShopRechargeRequest.Status.PENDING)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_reviewer_can_confirm_and_replay_only_the_chosen_event(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.reviewer)
        self.assertEqual(client.get(self.review_url).status_code, 200)
        payload = {"decision": "confirm", "event_index": "4", "verified": "on"}
        self.assertEqual(client.post(self.review_url, payload).status_code, 403)

        csrf = {"HTTP_X_CSRFTOKEN": client.cookies["csrftoken"].value}
        self.assertRedirects(client.post(self.review_url, payload, **csrf), self.detail_url)
        self.assertRedirects(client.post(self.review_url, payload, **csrf), self.detail_url)
        confirmed = confirm_recharge(self.recharge.pk, event_index=4, reviewed_by=self.reviewer, verified=True)
        self.account.refresh_from_db()
        self.assertEqual(confirmed.status, ShopRechargeRequest.Status.CREDITED)
        self.assertEqual(confirmed.reviewed_by_id, self.reviewer.pk)
        self.assertEqual(confirmed.event_id, self.event.pk)
        self.assertEqual(self.account.trx_balance_sun, 1_200_000)
        self.assertEqual(ShopLedgerEntry.objects.count(), 1)

    def test_reviewer_can_reject_without_ledger_write(self):
        self.client.force_login(self.reviewer)
        self.assertRedirects(self.client.post(self.review_url, {"decision": "reject"}), self.detail_url)
        rejected = reject_recharge(self.recharge.pk, reviewed_by=self.reviewer)
        self.assertEqual(rejected.status, ShopRechargeRequest.Status.REJECTED)
        self.assertEqual(rejected.reviewed_by_id, self.reviewer.pk)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_reviewer_role_revocation_denies_current_session_and_service_requests(self):
        self.client.force_login(self.reviewer)
        self.assertEqual(self.client.get(self.review_url).status_code, 200)
        self.reviewer.groups.remove(self.reviewer_group)

        self.assertEqual(self.client.get(self.detail_url).status_code, 403)
        self.assertEqual(self.client.post(self.review_url, {"decision": "reject"}).status_code, 403)
        with self.assertRaises(RechargeError):
            confirm_recharge(self.recharge.pk, event_index=4, reviewed_by=self.reviewer, verified=True)
        with self.assertRaises(RechargeError):
            reject_recharge(self.recharge.pk, reviewed_by=self.reviewer)
        self.recharge.refresh_from_db()
        self.assertEqual(self.recharge.status, ShopRechargeRequest.Status.PENDING)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_removing_role_marker_denies_review_even_if_group_membership_remains(self):
        self.client.force_login(self.reviewer)
        self.assertEqual(self.client.get(self.review_url).status_code, 200)
        marker = self.reviewer_group.permissions.get(codename=BACKOFFICE_ROLE_PERMISSIONS[COMMERCE_REVIEWER_GROUP])
        self.reviewer_group.permissions.remove(marker)
        self.reviewer.user_permissions.add(marker)

        self.assertEqual(self.client.get(self.review_url).status_code, 403)
        with self.assertRaises(RechargeError):
            confirm_recharge(self.recharge.pk, event_index=4, reviewed_by=self.reviewer, verified=True)
        self.recharge.refresh_from_db()
        self.assertEqual(self.recharge.status, ShopRechargeRequest.Status.PENDING)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_service_reloads_existing_reviewer_status_and_admin_access(self):
        users = get_user_model().objects
        for update in ({"is_active": False}, {"is_staff": False}):
            with self.subTest(update=update):
                users.filter(pk=self.reviewer.pk).update(**update)
                with self.assertRaises(RechargeError):
                    confirm_recharge(self.recharge.pk, event_index=4, reviewed_by=self.reviewer, verified=True)
                with self.assertRaises(RechargeError):
                    reject_recharge(self.recharge.pk, reviewed_by=self.reviewer)
                users.filter(pk=self.reviewer.pk).update(is_active=True, is_staff=True)
        users.filter(pk=self.operator.pk).update(is_active=False)
        with self.assertRaises(RechargeError):
            reject_recharge(self.recharge.pk, reviewed_by=self.operator)
        self.recharge.refresh_from_db()
        self.assertEqual(self.recharge.status, ShopRechargeRequest.Status.PENDING)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_staff_cannot_reassign_shop_account_by_editing_user_telegram_id(self):
        agent = get_user_model().objects.create_user(username="user-editor", is_staff=True)
        agent.user_permissions.add(Permission.objects.get(
            content_type__app_label="botcore", codename="change_telegramuser",
        ))
        self.account.trx_balance_sun = 1_000_000
        self.account.save(update_fields=["trx_balance_sun"])
        self.client.force_login(agent)
        endpoint = reverse("admin:botcore_telegramuser_change", args=[self.account.user_id])

        response = self.client.post(endpoint, {
            "telegram_id": "90003", "first_name": "资料更新", "message_count": "0", "is_active": "on",
        })

        self.assertEqual(response.status_code, 302)
        self.account.user.refresh_from_db()
        self.assertEqual(self.account.user.telegram_id, 20002)
        self.assertEqual(self.account.user.first_name, "资料更新")
        self.assertEqual(shop_summary(ShopOwner(self.bot.pk, 10001, 20002)).trx_balance_sun, 1_000_000)
        self.assertEqual(shop_summary(ShopOwner(self.bot.pk, 10001, 90003)).trx_balance_sun, 0)

    def test_operator_must_post_verified_scanner_event_with_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.operator)
        response = client.get(self.review_url)
        self.assertContains(response, "我已核验链上实际到账及申请人归属")
        self.assertContains(response, "索引 4")
        self.assertNotContains(response, "索引 5")
        self.assertContains(response, RECIPIENT)
        self.recharge.refresh_from_db()
        self.assertEqual(self.recharge.status, ShopRechargeRequest.Status.PENDING)

        payload = {"decision": "confirm", "event_index": "4", "verified": "on"}
        self.assertEqual(client.post(self.review_url, payload).status_code, 403)
        csrf = {"HTTP_X_CSRFTOKEN": client.cookies["csrftoken"].value}
        response = client.post(self.review_url, {"decision": "confirm", "event_index": "4"}, **csrf)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].has_error("verified", "required"))
        response = client.post(self.review_url, {**payload, "event_index": "5"}, **csrf)
        self.assertTrue(response.context["form"].has_error("event_index", "invalid_choice"))
        self.recharge.refresh_from_db()
        self.assertEqual(self.recharge.status, ShopRechargeRequest.Status.PENDING)
        self.assertFalse(ShopLedgerEntry.objects.exists())

        self.assertRedirects(client.post(self.review_url, payload, **csrf), self.detail_url)
        self.assertRedirects(client.post(self.review_url, payload, **csrf), self.detail_url)
        self.account.refresh_from_db()
        self.recharge.refresh_from_db()
        self.assertEqual(self.recharge.status, ShopRechargeRequest.Status.CREDITED)
        self.assertEqual(self.recharge.reviewed_by_id, self.operator.pk)
        self.assertEqual(self.recharge.event_id, self.event.pk)
        self.assertEqual(self.account.trx_balance_sun, 1_200_000)
        self.assertEqual(ShopLedgerEntry.objects.count(), 1)

    def test_reject_uses_a_distinct_post_and_writes_no_credit(self):
        self.client.force_login(self.operator)
        self.assertRedirects(self.client.post(self.review_url, {"decision": "reject"}), self.detail_url)
        self.recharge.refresh_from_db()
        self.assertEqual(self.recharge.status, ShopRechargeRequest.Status.REJECTED)
        self.assertEqual(self.recharge.reviewed_by_id, self.operator.pk)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    @override_settings(TRON_REDIS_URL="redis://example.test/0")
    def test_historical_redis_review_reads_requested_contract_index_directly(self):
        self.client.force_login(self.operator)
        store = MemoryTronStore()

        def observe(txn):
            txn.put("events", 17, {
                "tx_id": TX_ID.upper(), "event_index": 4, "block_number": 100,
                "currency": "TRX", "contract_address": "", "from_address": SENDER,
                "to_address": RECIPIENT, "amount_sun": 1_500_000,
            })
            txn.put("event_index", f"{TX_ID.upper()}:4", {"id": 17})

        store.atomic(observe)
        payload = {"decision": "confirm", "event_index": "4", "verified": "on"}
        with (
            patch("botcore.commerce.recharges.get_tron_store", return_value=store),
            patch.object(store, "records", side_effect=AssertionError("cannot scan the legacy archive")),
        ):
            response = self.client.get(self.review_url)
            self.assertContains(response, "历史合约索引")
            response = self.client.post(self.review_url, {**payload, "event_index": "8"})
            self.assertContains(response, "未找到唯一的扫块事件")
            self.assertRedirects(self.client.post(self.review_url, payload), self.detail_url)
            self.assertRedirects(self.client.post(self.review_url, payload), self.detail_url)

        self.recharge.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(self.recharge.status, ShopRechargeRequest.Status.CREDITED)
        self.assertEqual(self.recharge.redis_event_index, 4)
        self.assertIsNone(self.recharge.event_id)
        self.assertEqual(self.account.trx_balance_sun, 1_500_000)
        self.assertEqual(ShopLedgerEntry.objects.count(), 1)

    @override_settings(TRON_REDIS_URL="redis://example.test/0")
    def test_redis_unavailable_disables_confirmation_without_using_sql_copy(self):
        self.client.force_login(self.operator)
        with patch("botcore.commerce.recharges.get_tron_store", side_effect=TronRedisUnavailable("unavailable")):
            response = self.client.get(self.review_url)
            self.assertContains(response, "TRON 事件存储暂时不可用")
            response = self.client.post(self.review_url, {"decision": "confirm", "event_index": "4", "verified": "on"})
            self.assertContains(response, "TRON 事件存储暂时不可用")
        self.recharge.refresh_from_db()
        self.assertEqual(self.recharge.status, ShopRechargeRequest.Status.PENDING)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_shop_and_chain_records_do_not_allow_direct_admin_writes(self):
        self.client.force_login(self.operator)
        for url in (
            self.detail_url,
            reverse("admin:botcore_shopaccount_change", args=[self.account.pk]),
            reverse("admin:botcore_trontransferevent_change", args=[self.event.pk]),
            reverse("admin:botcore_trontransferevent_delete", args=[self.event.pk]),
            reverse("admin:botcore_trontransferevent_add"),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url, {"amount_sun": "99999"}).status_code, 403)

    def test_superuser_can_configure_shop_and_deliver_orders(self):
        self.client.force_login(self.operator)
        endpoint = reverse("admin:botcore_shopreceivingaddress_add")
        payload = {"enabled": "on", "bot": self.bot.pk, "telegram_bot_id": 10001, "address": RECIPIENT}
        self.assertEqual(self.client.post(endpoint, {**payload, "address": "T-invalid"}).status_code, 200)
        self.assertFalse(ShopReceivingAddress.objects.exists())
        self.assertEqual(self.client.post(endpoint, {**payload, "telegram_bot_id": 10002}).status_code, 200)
        self.assertFalse(ShopReceivingAddress.objects.exists())
        self.assertEqual(self.client.post(endpoint, payload).status_code, 302)
        self.assertEqual(ShopReceivingAddress.objects.get().address, RECIPIENT)

        endpoint = reverse("admin:botcore_shopproduct_add")
        self.assertEqual(self.client.post(endpoint, {
            "bot": self.bot.pk, "name": "测试商品", "currency": "TRX", "price_sun": 1_000_000,
            "stock": 5, "enabled": "on",
        }).status_code, 302)
        product = ShopProduct.objects.get()
        order = ShopOrder.objects.create(
            product=product, account=self.account, request_id=uuid4(), product_name=product.name,
            quantity=1, currency="TRX", unit_price_sun=1_000_000, total_sun=1_000_000,
        )
        endpoint = reverse("admin:botcore_shoporder_changelist")
        self.assertEqual(self.client.post(endpoint, {
            "action": "mark_delivered", "_selected_action": order.pk, "index": "0",
        }).status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, ShopOrder.Status.DELIVERED)
        self.assertIsNotNone(order.delivered_at)

    def test_stale_product_form_does_not_restore_decremented_stock(self):
        self.client.force_login(self.operator)
        product = ShopProduct.objects.create(
            bot=self.bot, name="测试商品", currency="TRX", price_sun=1_000_000, stock=5,
        )
        url = reverse("admin:botcore_shopproduct_change", args=[product.pk])
        form = self.client.get(url).context["adminform"].form
        ShopProduct.objects.filter(pk=product.pk).update(stock=4)
        payload = {
            "name": "修改名称", "currency": "TRX", "price_sun": 1_000_000,
            "stock": "5", "enabled": "on", "edit_snapshot": form.initial["edit_snapshot"],
        }
        response = self.client.post(url, payload)
        self.assertContains(response, "商品资料或库存已变化")
        product.refresh_from_db()
        self.assertEqual((product.name, product.stock), ("测试商品", 4))

        form = self.client.get(url).context["adminform"].form
        self.assertEqual(self.client.post(url, {
            **payload, "stock": "4", "edit_snapshot": form.initial["edit_snapshot"],
        }).status_code, 302)
        product.refresh_from_db()
        self.assertEqual((product.name, product.stock), ("修改名称", 4))


@override_settings(TRON_REDIS_URL="")
class CommerceReviewConcurrencyTests(TransactionTestCase):
    def test_two_reviewers_confirming_the_same_receipt_write_one_credit(self):
        group, _ = Group.objects.get_or_create(name=COMMERCE_REVIEWER_GROUP)
        reviewers = [get_user_model().objects.create_user(username=f"reviewer-{i}", is_staff=True) for i in range(2)]
        group.user_set.add(*reviewers)
        bot = TelegramBot.objects.create(name="商城", telegram_id=10001)
        user = TelegramUser.objects.create(telegram_id=20002)
        account = ShopAccount.objects.create(bot=bot, telegram_bot_id=10001, user=user)
        recharge = ShopRechargeRequest.objects.create(account=account, tx_id=TX_ID, receiving_address=RECIPIENT)
        TronTransferEvent.objects.create(
            tx_id=TX_ID, event_index=4, block_number=100,
            currency="TRX", from_address=SENDER, to_address=RECIPIENT, amount_sun=1_200_000,
        )
        ready = Barrier(2, timeout=10)

        def approve(reviewer):
            try:
                ready.wait()
                for attempt in range(10):
                    try:
                        result = confirm_recharge(recharge.pk, event_index=4, reviewed_by=reviewer, verified=True)
                        return result.reviewed_by_id
                    except OperationalError as exc:
                        # SQLite 内存库竞争时，按同一交易事件重试审核。
                        if "locked" not in str(exc) or attempt == 9:
                            raise
                        sleep(0.02)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            reviewed_by_ids = list(pool.map(approve, reviewers))
        recharge.refresh_from_db()
        account.refresh_from_db()
        self.assertIn(recharge.reviewed_by_id, [reviewer.pk for reviewer in reviewers])
        self.assertEqual(reviewed_by_ids, [recharge.reviewed_by_id] * 2)
        self.assertEqual(account.trx_balance_sun, 1_200_000)
        self.assertEqual(ShopLedgerEntry.objects.count(), 1)
