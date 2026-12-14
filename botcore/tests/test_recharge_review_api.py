"""从充值详情审核升级前申请，复用原始扫块凭证和审核事务。"""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.db import IntegrityError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from botcore.api.operator_access import COMMERCE_REVIEWER_GROUP, OPERATOR_GROUP
from botcore.commerce.models import ShopAccount, ShopLedgerEntry
from botcore.commerce.recharges import ShopRechargeRequest
from botcore.models import TelegramBot, TelegramUser, TronTransferEvent
from botcore.tests.tron_store_fake import MemoryTronStore
from botcore.tron.addresses import hex_to_address
from botcore.tron.redis_store import TronRedisUnavailable


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True, ALLOWED_HOSTS=["127.0.0.1"], TRON_REDIS_URL="")
class RechargeReviewApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("review-admin")
        cls.reviewer = get_user_model().objects.create_user("reviewer", is_staff=True)
        cls.role = Group.objects.get(name=COMMERCE_REVIEWER_GROUP)
        cls.reviewer.groups.add(cls.role)
        cls.bot = TelegramBot.objects.create(name="历史商城", telegram_id=9_007_199_254_740_993)
        cls.user = TelegramUser.objects.create(telegram_id=9_007_199_254_740_995)
        cls.account = ShopAccount.objects.create(bot=cls.bot, telegram_bot_id=cls.bot.telegram_id, user=cls.user)
        cls.claim = ShopRechargeRequest.objects.create(
            order_number="RCL1", account=cls.account, tx_id="ab" * 32, receiving_address=hex_to_address("cd" * 20),
        )
        cls.event = TronTransferEvent.objects.create(
            tx_id=cls.claim.tx_id.upper(), event_index=4, block_number=9_007_199_254_740_993, currency="TRX",
            from_address=hex_to_address("ef" * 20), to_address=cls.claim.receiving_address, amount_sun=1_200_001,
        )
        cls.url = reverse("shop-recharge-review", args=[cls.claim.order_number])
        cls.query = {"bot": cls.bot.pk}

    def setUp(self):
        self.client = APIClient(HTTP_HOST="127.0.0.1")
        self.client.force_login(self.reviewer)

    def preview(self, url=None, **query):
        response = self.client.get(url or self.url, {**self.query, **query})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def decision(self, preview, action="confirm"):
        payload = {**self.query, "decision": action, "verified": True, "snapshot": preview["snapshot"]}
        if action == "confirm":
            event = preview["receipts"][0]
            payload.update(event_index=event["event_index"], snapshot=event["snapshot"])
        return payload

    def post(self, payload, url=None):
        return self.client.post(url or self.url, payload, format="json")

    def assert_pending(self):
        self.claim.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(self.claim.status, "pending")
        self.assertIsNone(self.claim.reviewed_by_id)
        self.assertEqual(self.account.trx_balance_sun, 0)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_local_access_staff_without_role_and_revoked_role_cannot_review(self):
        payload = self.decision(self.preview())
        self.client.logout()
        with override_settings(DEBUG=True, BOT_BACKOFFICE_REQUIRE_AUTH=False):
            self.assertEqual(self.client.get(self.url, self.query).status_code, 401)
            self.assertEqual(self.post(payload).status_code, 401)
        operator = get_user_model().objects.create_user("operator", is_staff=True)
        operator.groups.add(Group.objects.get(name=OPERATOR_GROUP))
        staff = get_user_model().objects.create_user("staff", is_staff=True)
        staff.user_permissions.add(*Permission.objects.filter(content_type__app_label="botcore"))
        nonstaff = get_user_model().objects.create_user("nonstaff", is_superuser=True)
        for user in (operator, staff, nonstaff):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url, self.query).status_code, 403)
            self.assertEqual(self.post(payload).status_code, 403)
        self.client.force_login(self.reviewer)
        self.reviewer.groups.remove(self.role)
        self.assertEqual(self.post(payload).status_code, 403)
        self.reviewer.groups.add(self.role)
        self.reviewer.user_permissions.add(*self.role.permissions.all())
        self.role.permissions.clear()
        self.assertEqual(self.client.get(self.url, self.query).status_code, 403)
        self.assertEqual(self.post(payload).status_code, 403)
        self.assert_pending()

    def test_preview_filters_receipts_and_preserves_decimal_strings(self):
        self.assertEqual(self.url, "/api/commerce/recharges/RCL1/review/")
        TronTransferEvent.objects.create(
            tx_id=self.claim.tx_id, event_index=5, block_number=77, currency="TRX",
            from_address=self.event.from_address, to_address=hex_to_address("12" * 20), amount_sun=7_000_000,
        )
        preview = self.preview()
        self.assertEqual(preview["order_number"], self.claim.order_number)
        self.assertEqual(preview["bot"], self.bot.pk)
        self.assertEqual(preview["telegram_bot_id"], str(self.bot.telegram_id))
        self.assertEqual(preview["telegram_user_id"], str(self.user.telegram_id))
        self.assertEqual(preview["tx_id"], self.claim.tx_id)
        self.assertEqual(preview["receiving_address"], self.claim.receiving_address)
        self.assertFalse(preview["historical_lookup"])
        receipt, = preview["receipts"]
        self.assertEqual(receipt["event_index"], 4)
        self.assertEqual(receipt["block_number"], str(self.event.block_number))
        self.assertIsNone(receipt["block_timestamp"])
        self.assertEqual((receipt["currency"], receipt["amount"]), ("TRX", "1.200001"))
        self.assertEqual(receipt["from_address"], self.event.from_address)
        self.assertEqual(receipt["to_address"], self.event.to_address)
        self.assertEqual(receipt["contract_address"], "")
        self.assertNotEqual(receipt["snapshot"], preview["snapshot"])
        self.assertEqual(self.post({**self.decision(preview), "event_index": 5}).status_code, 409)
        self.assert_pending()

    def test_confirm_checks_csrf_and_replays_only_the_original_decision(self):
        self.client = APIClient(enforce_csrf_checks=True, HTTP_HOST="127.0.0.1")
        self.client.force_login(self.reviewer)
        preview = self.preview()
        payload = self.decision(preview)
        self.assertEqual(self.post(payload).status_code, 403)
        self.assert_pending()
        token = self.client.get(reverse("backoffice-session")).json()["csrf_token"]
        self.client.credentials(HTTP_X_CSRFTOKEN=token)
        confirmed = self.post(payload)
        self.assertEqual(confirmed.status_code, 200)
        self.assertEqual(confirmed.json()["status"], "credited")
        self.assertEqual(confirmed.json()["bot"], self.bot.pk)
        self.assertEqual(confirmed.json()["order_number"], self.claim.order_number)
        self.assertTrue(confirmed.json()["reviewed_at"])
        self.assertEqual(self.post(payload).json(), confirmed.json())
        self.assertEqual(self.post(self.decision(preview, "reject")).status_code, 409)
        self.assertEqual(self.post({**payload, "event_index": 1}).status_code, 409)
        self.assertEqual(self.client.get(self.url, self.query).status_code, 409)
        self.claim.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(self.claim.reviewed_by_id, self.reviewer.pk)
        self.assertEqual(self.claim.event_id, self.event.pk)
        self.assertEqual(self.account.trx_balance_sun, self.event.amount_sun)
        self.assertEqual(ShopLedgerEntry.objects.get().amount_sun, self.event.amount_sun)

    def test_rejection_is_final_and_replay_preserves_first_reviewer(self):
        preview = self.preview()
        self.client.force_login(self.admin)
        rejected = self.post(self.decision(self.preview(), "reject"))
        self.assertEqual(rejected.status_code, 200)
        self.assertEqual(rejected.json()["status"], "rejected")
        self.client.force_login(self.reviewer)
        self.assertEqual(self.post(self.decision(preview, "reject")).json(), rejected.json())
        self.assertEqual(self.post(self.decision(preview)).status_code, 409)
        self.claim.refresh_from_db()
        self.assertEqual(self.claim.reviewed_by_id, self.admin.pk)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_admin_must_review_under_own_session_and_failed_save_can_be_retried(self):
        reviewer_payload = self.decision(self.preview())
        self.client.force_login(self.admin)
        self.assertEqual(self.post(reviewer_payload).status_code, 409)
        payload = self.decision(self.preview())
        with patch.object(ShopRechargeRequest, "save", side_effect=IntegrityError("模拟凭证写入竞争")):
            self.assertEqual(self.post(payload).status_code, 409)
        self.assert_pending()
        result = self.post(payload)
        self.assertEqual(result.status_code, 200)
        self.client.force_login(self.reviewer)
        self.assertEqual(self.post(reviewer_payload).json(), result.json())
        self.claim.refresh_from_db()
        self.assertEqual(self.claim.reviewed_by_id, self.admin.pk)
        self.assertEqual(ShopLedgerEntry.objects.count(), 1)

    def test_strict_input_rejects_manual_amounts_invalid_types_and_missing_confirmation(self):
        preview = self.preview()
        confirm = self.decision(preview)
        reject = self.decision(preview, "reject")
        for payload in (confirm, reject):
            for key in payload:
                with self.subTest(action=payload["decision"], omitted=key):
                    self.assertEqual(self.post({k: v for k, v in payload.items() if k != key}).status_code, 400)
        for changes in (
            {"verified": False}, {"verified": 1}, {"verified": "true"}, {"event_index": False},
            {"event_index": "0"}, {"event_index": -1}, {"event_index": 2**31}, {"event_index": 1.5},
            {"bot": True}, {"bot": str(self.bot.pk)}, {"amount": "10"}, {"amount_sun": 100},
            {"decision": "credit"}, {"currency": "USDT"}, {"reviewed_by": self.admin.pk}, {"snapshot": "bad"},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.post({**confirm, **changes}).status_code, 400)
        self.assertEqual(self.post({**reject, "event_index": 0}).status_code, 400)
        self.assertEqual(self.post({**reject, "verified": False}).status_code, 400)
        for query in ({}, {"bot": "invalid"}, {**self.query, "event_index": -1}):
            self.assertEqual(self.client.get(self.url, query).status_code, 400)
        self.assert_pending()

    def test_mismatched_bot_and_automatic_order_never_allow_manual_review(self):
        other = TelegramBot.objects.create(name=self.bot.name)
        preview = self.preview()
        self.assertEqual(self.client.get(self.url, {"bot": other.pk}).status_code, 404)
        order = ShopRechargeRequest.objects.create(
            account=self.account, receiving_address=self.claim.receiving_address, currency="TRX",
            requested_amount_sun=1_000_000, expected_amount_sun=1_000_100,
            expires_at=timezone.now() + timedelta(minutes=30),
        )
        url = reverse("shop-recharge-review", args=[order.order_number])
        self.assertEqual(self.client.get(url, self.query).status_code, 409)
        for action in ("confirm", "reject"):
            payload = self.decision(preview, action)
            self.assertEqual(self.post({**payload, "bot": other.pk}).status_code, 404)
            self.assertEqual(self.post(payload, url).status_code, 409)
        order.refresh_from_db()
        self.assertEqual(order.status, "pending")
        self.assert_pending()

    def test_stale_receipt_or_changed_claim_requires_a_new_preview(self):
        preview = self.preview()
        confirm = self.decision(preview)
        self.assertEqual(self.post({**confirm, "snapshot": preview["snapshot"]}).status_code, 409)
        TronTransferEvent.objects.filter(pk=self.event.pk).update(amount_sun=2_000_000)
        self.assertEqual(self.post(confirm).status_code, 409)
        self.assertEqual(self.preview()["receipts"][0]["amount"], "2")
        ShopRechargeRequest.objects.filter(pk=self.claim.pk).update(tx_id="ff" * 32)
        self.assertEqual(self.post(self.decision(preview, "reject")).status_code, 409)
        self.assert_pending()

    def test_reviewer_can_reject_without_a_receipt_but_cannot_approve(self):
        self.event.delete()
        preview = self.preview()
        self.assertEqual(preview["receipts"], [])
        reject = self.decision(preview, "reject")
        self.assertEqual(self.post({**reject, "decision": "confirm", "event_index": 4}).status_code, 409)
        self.assertEqual(self.post(reject).status_code, 200)
        self.claim.refresh_from_db()
        self.assertEqual(self.claim.status, "rejected")
        self.assertEqual(self.claim.reviewed_by_id, self.reviewer.pk)
        self.assertFalse(ShopLedgerEntry.objects.exists())

    def test_same_receipt_cannot_be_used_by_a_second_claimant(self):
        account = ShopAccount.objects.create(
            bot=self.bot, telegram_bot_id=self.bot.telegram_id, user=TelegramUser.objects.create(telegram_id=77),
        )
        other = ShopRechargeRequest.objects.create(
            account=account, tx_id=self.claim.tx_id, receiving_address=self.claim.receiving_address,
        )
        url = reverse("shop-recharge-review", args=[other.order_number])
        first = self.decision(self.preview())
        second = self.decision(self.preview(url))
        self.assertEqual(self.post(first, url).status_code, 409)
        self.assertEqual(self.post(first).status_code, 200)
        self.assertEqual(self.post(second, url).status_code, 409)
        account.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(account.trx_balance_sun, 0)
        self.assertEqual(other.status, "pending")
        self.assertEqual(ShopLedgerEntry.objects.get().account_id, self.account.pk)

    @override_settings(TRON_REDIS_URL="redis://example.test/0")
    def test_legacy_redis_lookup_and_unavailable_store_do_not_use_sql_copy(self):
        TronTransferEvent.objects.filter(pk=self.event.pk).update(event_index=0)
        store = MemoryTronStore()

        def observe(txn):
            txn.put("events", 17, {
                "tx_id": self.claim.tx_id.upper(), "event_index": 0, "block_number": 100,
                "currency": "TRX", "contract_address": "", "from_address": self.event.from_address,
                "to_address": self.claim.receiving_address, "amount_sun": 1_500_000,
            })
            txn.put("event_index", f"{self.claim.tx_id.upper()}:0", {"id": 17})

        store.atomic(observe)
        with (
            patch("botcore.commerce.recharges.get_tron_store", return_value=store) as get_store,
            patch.object(store, "records", side_effect=AssertionError("禁止全量扫描历史记录")),
        ):
            preview = self.preview()
            self.assertTrue(preview["historical_lookup"])
            self.assertEqual(preview["receipts"], [])
            self.assertEqual(self.client.get(self.url, {**self.query, "event_index": 8}).status_code, 409)
            match = self.preview(event_index=0)
            self.assertEqual(match["receipts"][0]["amount"], "1.5")
            payload = self.decision(match)
            get_store.side_effect = TronRedisUnavailable("模拟存储故障")
            self.assertEqual(self.client.get(self.url, self.query).status_code, 503)
            self.assertEqual(self.post(payload).status_code, 503)
            self.assert_pending()
            get_store.side_effect = None
            confirmed = self.post(payload)
            self.assertEqual(confirmed.status_code, 200)
            get_store.side_effect = AssertionError("重放成功审核不应再读取凭证")
            self.assertEqual(self.post(payload).json(), confirmed.json())
        self.claim.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(self.account.trx_balance_sun, 1_500_000)
        self.assertIsNone(self.claim.event_id)
        self.assertEqual(self.claim.redis_event_index, 0)
        self.assertEqual(ShopLedgerEntry.objects.get().amount_sun, 1_500_000)
