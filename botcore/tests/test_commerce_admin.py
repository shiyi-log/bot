from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import sleep
from uuid import uuid4

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.db import OperationalError, connections
from django.test import TestCase, TransactionTestCase, override_settings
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
from botcore.tron.addresses import hex_to_address


SENDER = hex_to_address("41" + "00" * 20)
RECIPIENT = hex_to_address("41" + "00" * 19 + "01")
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

    def test_recharge_and_address_admin_routes_are_removed_even_for_superusers(self):
        address = ShopReceivingAddress.objects.create(
            bot=self.bot, telegram_bot_id=self.bot.telegram_id, address=RECIPIENT,
        )
        self.client.force_login(self.operator)
        index = self.client.get(reverse("admin:index"))
        self.assertContains(index, reverse("admin:botcore_shopproduct_changelist"))
        for model in (ShopReceivingAddress, ShopRechargeRequest):
            self.assertFalse(admin.site.is_registered(model))
            self.assertNotContains(index, f"/admin/botcore/{model._meta.model_name}/")
        for path in (
            "shopreceivingaddress/",
            "shopreceivingaddress/add/",
            f"shopreceivingaddress/{address.pk}/change/",
            "shoprechargerequest/",
            f"shoprechargerequest/{self.recharge.pk}/change/",
            f"shoprechargerequest/{self.recharge.pk}/review/",
        ):
            with self.subTest(path=path):
                url = f"/admin/botcore/{path}"
                self.assertEqual(self.client.get(url).status_code, 404)
                self.assertEqual(self.client.post(url, {"address": SENDER, "decision": "reject"}).status_code, 404)
        self.recharge.refresh_from_db()
        self.assertEqual(self.recharge.status, ShopRechargeRequest.Status.PENDING)
        address.refresh_from_db()
        self.assertEqual(address.address, RECIPIENT)
        self.assertTrue(address.enabled)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_staff_model_permissions_do_not_grant_shop_access(self):
        self.client.force_login(self.staff)
        for url in (
            reverse("admin:botcore_shopproduct_add"),
            reverse("admin:botcore_shopaccount_changelist"),
            reverse("admin:botcore_shoporder_changelist"),
            reverse("admin:botcore_shopledgerentry_changelist"),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)

    @override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
    def test_reviewer_cannot_use_django_admin_to_inspect_or_change_other_records(self):
        self.client.force_login(self.reviewer)
        for url in (
            reverse("admin:botcore_shopaccount_change", args=[self.account.pk]),
            reverse("admin:botcore_shopproduct_changelist"),
            reverse("admin:botcore_shoporder_changelist"),
            reverse("admin:botcore_shopledgerentry_changelist"),
            reverse("admin:botcore_trontransferevent_changelist"),
            reverse("admin:botcore_telegrambot_changelist"),
            reverse("admin:auth_user_changelist"),
            reverse("admin:auth_group_changelist"),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)
                self.assertEqual(self.client.post(url, {"amount_sun": "9000000"}).status_code, 403)
        self.recharge.refresh_from_db()
        self.assertEqual(self.recharge.status, ShopRechargeRequest.Status.PENDING)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_reviewer_can_confirm_and_replay_only_the_chosen_event(self):
        confirm_recharge(self.recharge.pk, event_index=4, reviewed_by=self.reviewer, verified=True)
        confirmed = confirm_recharge(self.recharge.pk, event_index=4, reviewed_by=self.reviewer, verified=True)
        self.account.refresh_from_db()
        self.assertEqual(confirmed.status, ShopRechargeRequest.Status.CREDITED)
        self.assertEqual(confirmed.reviewed_by_id, self.reviewer.pk)
        self.assertEqual(confirmed.event_id, self.event.pk)
        self.assertEqual(self.account.trx_balance_sun, 1_200_000)
        self.assertEqual(ShopLedgerEntry.objects.count(), 1)

    def test_reviewer_can_reject_without_ledger_write(self):
        reject_recharge(self.recharge.pk, reviewed_by=self.reviewer)
        rejected = reject_recharge(self.recharge.pk, reviewed_by=self.reviewer)
        self.assertEqual(rejected.status, ShopRechargeRequest.Status.REJECTED)
        self.assertEqual(rejected.reviewed_by_id, self.reviewer.pk)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_reviewer_role_revocation_denies_service_requests(self):
        self.reviewer.groups.remove(self.reviewer_group)

        with self.assertRaises(RechargeError):
            confirm_recharge(self.recharge.pk, event_index=4, reviewed_by=self.reviewer, verified=True)
        with self.assertRaises(RechargeError):
            reject_recharge(self.recharge.pk, reviewed_by=self.reviewer)
        self.recharge.refresh_from_db()
        self.assertEqual(self.recharge.status, ShopRechargeRequest.Status.PENDING)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_removing_role_marker_denies_review_even_if_group_membership_remains(self):
        marker = self.reviewer_group.permissions.get(codename=BACKOFFICE_ROLE_PERMISSIONS[COMMERCE_REVIEWER_GROUP])
        self.reviewer_group.permissions.remove(marker)
        self.reviewer.user_permissions.add(marker)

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

    def test_shop_and_chain_records_do_not_allow_direct_admin_writes(self):
        self.client.force_login(self.operator)
        for url in (
            reverse("admin:botcore_shopaccount_change", args=[self.account.pk]),
            reverse("admin:botcore_trontransferevent_change", args=[self.event.pk]),
            reverse("admin:botcore_trontransferevent_delete", args=[self.event.pk]),
            reverse("admin:botcore_trontransferevent_add"),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url, {"amount_sun": "99999"}).status_code, 403)

    def test_superuser_can_configure_products_and_deliver_orders(self):
        self.client.force_login(self.operator)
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

    def test_auto_slot_uses_free_column_and_preserves_explicit_column(self):
        self.client.force_login(self.operator)
        fields = {"bot": self.bot, "currency": "TRX", "price_sun": 100}
        ShopProduct.objects.create(**fields, name="首行", row=1, position=1)
        ShopProduct.objects.create(**fields, name="末行", row=2**31 - 1, position=1)
        url = reverse("admin:botcore_shopproduct_add")
        form = self.client.get(url).context["adminform"].form
        self.assertIsNone(form["position"].value())
        for column, expected in (("", 2), ("5", 5)):
            with self.subTest(column=column):
                name = f"自动行号{expected}"
                result = self.client.post(url, {
                    "bot": self.bot.pk, "name": name, "currency": "TRX", "price_sun": "100",
                    "row": "", "position": column,
                })
                self.assertEqual(result.status_code, 302)
                product = ShopProduct.objects.get(bot=self.bot, name=name)
                self.assertEqual((product.row, product.position), (1, expected))

    def test_product_slot_conflict_is_a_form_error_for_readonly_bot(self):
        self.client.force_login(self.operator)
        fields = {"bot": self.bot, "currency": "TRX", "price_sun": 100}
        ShopProduct.objects.create(**fields, name="原商品", row=2, position=4, enabled=False)
        current = ShopProduct.objects.create(**fields, name="移动商品", row=3, position=1)
        url = reverse("admin:botcore_shopproduct_change", args=[current.pk])
        form = self.client.get(url).context["adminform"].form
        response = self.client.post(url, {
            "name": current.name, "price_sun": 100, "currency": "TRX", "row": 2, "position": 4,
            "edit_snapshot": form.initial["edit_snapshot"],
        })
        self.assertIn("position", response.context["adminform"].form.errors)
        current.refresh_from_db()
        self.assertEqual((current.row, current.position), (3, 1))

    def test_subscription_days_are_validated_and_part_of_the_edit_snapshot(self):
        self.client.force_login(self.operator)
        create = reverse("admin:botcore_shopproduct_add")
        payload = {
            "bot": self.bot.pk, "name": "会员", "currency": "TRX", "price_sun": 1_000_000,
            "subscription_days": 30, "enabled": "on",
        }
        invalid = self.client.post(create, {**payload, "subscription_days": 3651})
        self.assertIn("subscription_days", invalid.context["adminform"].form.errors)
        self.assertFalse(ShopProduct.objects.exists())
        self.assertEqual(self.client.post(create, payload).status_code, 302)
        product = ShopProduct.objects.get()
        self.assertEqual(product.subscription_days, 30)
        edit = reverse("admin:botcore_shopproduct_change", args=[product.pk])
        form = self.client.get(edit).context["adminform"].form
        self.assertNotIn("create_request_id", form.fields)
        self.assertNotIn("create_request_digest", form.fields)
        payload["edit_snapshot"] = form.initial["edit_snapshot"]
        self.assertContains(self.client.post(edit, {**payload, "subscription_days": 0}), "不能相互转换")
        self.assertEqual(self.client.post(edit, {**payload, "subscription_days": 7}).status_code, 302)
        self.assertContains(self.client.post(edit, payload), "商品资料或库存已变化")
        product.refresh_from_db()
        self.assertEqual(product.subscription_days, 7)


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
