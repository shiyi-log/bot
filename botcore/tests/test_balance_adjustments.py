"""验证管理员余额调整、流水、权限和请求重放。"""

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, OperationalError, connections, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from botcore.api.balance_adjustments import AdjustmentInput
from botcore.api.operator_access import COMMERCE_REVIEWER_GROUP
from botcore.bot.transport import TelegramTransport
from botcore.bot.updates import handle_update
from botcore.commerce.adjustments import AdjustmentConflict, adjust_balance, wallet_version
from botcore.commerce.models import ShopAccount, ShopBalanceAdjustment, ShopLedgerEntry, ShopOrder
from botcore.commerce.services import MAX_AMOUNT_SUN, ShopOwner, credit_balance
from botcore.models import (
    ModuleSwitch, OperationLog, OperationLogSettings, TelegramBot, TelegramBotButton, TelegramBotUser, TelegramUser,
)


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
class BalanceAdjustmentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser(username="balance-admin")
        cls.bot = TelegramBot.objects.create(name="调账测试", telegram_id=9_007_199_254_740_995, enabled=True)
        cls.user = TelegramUser.objects.create(telegram_id=9_007_199_254_740_993)
        cls.link = TelegramBotUser.objects.create(bot=cls.bot, user=cls.user)
        cls.scope = {"bot": cls.bot.pk, "user": cls.user.pk, "telegram_bot_id": str(cls.bot.telegram_id)}
        cls.url = reverse("shop-balance-adjustment-list")
        cls.owner = ShopOwner(cls.bot.pk, cls.bot.telegram_id, cls.user.telegram_id)

    def setUp(self):
        self.client = APIClient()
        self.client.force_login(self.admin)
        self.payload = {
            **self.scope, "telegram_user_id": str(self.user.telegram_id), "currency": "TRX",
            "request_id": str(uuid4()), "reason": "核对后修正", "balance_version": self.directory()["balance_version"],
            "expected_balance": "0", "target_balance": "20.000001",
        }

    def directory(self):
        return self.client.get(reverse("telegram-user-detail", args=[self.user.pk]), {"bot": self.bot.pk}).json()

    def post(self, **changes):
        return self.client.post(self.url, {**self.payload, **changes}, format="json")

    def assert_unchanged(self):
        self.assertFalse(ShopAccount.objects.exists())
        self.assertFalse(ShopLedgerEntry.objects.exists())
        self.assertFalse(ShopBalanceAdjustment.objects.exists())

    def test_change_both_currencies_replay_after_debit_and_page_order_history(self):
        self.assertEqual(self.url, "/api/commerce/balance-adjustments/")
        self.assertEqual(self.directory()["telegram_bot_id"], str(self.bot.telegram_id))
        self.assertEqual(self.directory()["balance_version"], wallet_version(self.owner, 0, 0, None))
        self.assert_unchanged()
        first = self.post()
        self.assertEqual(first.status_code, 201, first.content)
        self.assertIn("no-store", first["Cache-Control"])
        order = first.json()
        self.assertEqual(order, {
            **self.scope, "telegram_user_id": str(self.user.telegram_id),
            "public_id": str(ShopBalanceAdjustment.objects.get().public_id), "currency": "TRX",
            "balance_before": "0", "balance_after": "20.000001", "amount": "20.000001",
            "reason": self.payload["reason"], "operator": self.admin.username, "created_at": order["created_at"],
        })
        log = OperationLog.objects.get(resource="shop-balances")
        self.assertEqual((log.action, log.status_code), ("create", 201))
        self.assertNotIn(self.payload["reason"], str(vars(log)))
        entry = ShopLedgerEntry.objects.get()
        self.assertEqual((entry.kind, entry.reference, entry.amount_sun), ("adjust", order["public_id"], 20_000_001))
        self.assertIsNone(entry.order_id)
        self.assertFalse(ShopOrder.objects.exists())
        current = self.directory()
        self.assertEqual(current["trx_balance"], "20.000001")
        self.assertNotEqual(current["balance_version"], self.payload["balance_version"])
        debit = self.post(
            request_id=str(uuid4()), balance_version=current["balance_version"], expected_balance="20.000001",
            target_balance="0",
        )
        self.assertEqual(debit.status_code, 201)
        self.assertEqual(debit.json()["amount"], "-20.000001")
        # 余额回到零也不接受旧版本。相同请求只回显原调整单。
        self.assertEqual(self.post(request_id=str(uuid4())).status_code, 409)
        repeated = self.post()
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(repeated.json(), order)
        self.assertEqual(self.directory()["trx_balance"], "0")
        maximum = self.post(
            request_id=str(uuid4()), currency="USDT", balance_version=self.directory()["balance_version"],
            target_balance="9223372036854.775807",
        )
        self.assertEqual(maximum.status_code, 201)
        self.assertEqual(ShopAccount.objects.get().usdt_balance_sun, MAX_AMOUNT_SUN)
        self.assertEqual(self.directory()["usdt_balance"], "9223372036854.775807")
        self.assertEqual(ShopLedgerEntry.objects.count(), 3)
        history = self.client.get(self.url, {**self.scope, "page_size": 2})
        self.assertIn("no-store", history["Cache-Control"])
        self.assertEqual(history.json()["count"], 3)
        self.assertEqual(history.json()["results"], [maximum.json(), debit.json()])
        self.assertEqual(self.client.get(self.url, {**self.scope, "page_size": 2, "page": 2}).json()["results"], [order])

    def test_changed_payload_operator_and_stale_wallet_never_replace_original_order(self):
        self.assertEqual(self.post().status_code, 201)
        for changes in (
            {"expected_balance": "1"}, {"target_balance": "1"}, {"reason": "另一原因"},
            {"currency": "USDT"}, {"balance_version": "f" * 64},
        ):
            self.assertEqual(self.post(**changes).status_code, 409)
        other = get_user_model().objects.create_superuser(username="other-adjustment-admin")
        self.client.force_login(other)
        self.assertEqual(self.post().status_code, 409)
        self.admin.delete()
        self.assertEqual(self.client.get(self.url, self.scope).json()["results"][0]["operator"], "balance-admin")
        version = self.directory()["balance_version"]
        self.assertEqual(self.post(request_id=str(uuid4()), balance_version=version).status_code, 409)
        credit_balance(self.owner, currency="USDT", amount_sun=1, reference="test-credit")
        self.assertEqual(self.post(
            request_id=str(uuid4()), balance_version=version, expected_balance="20.000001", target_balance="5",
        ).status_code, 409)
        self.assertEqual(ShopAccount.objects.get().trx_balance_sun, 20_000_001)
        self.assertEqual(ShopBalanceAdjustment.objects.count(), 1)

    def test_revoked_operator_cannot_replay_but_another_admin_can_reconcile_the_order(self):
        original = self.post()
        self.assertEqual(original.status_code, 201)
        self.admin.is_staff = False
        self.admin.save(update_fields=["is_staff"])
        self.assertEqual(self.post().status_code, 403)
        self.assertEqual(self.client.get(self.url, self.scope).status_code, 403)
        # 模拟请求已过 HTTP 鉴权、随后在进入事务前被撤权，重放同样要复核操作人。
        update = AdjustmentInput(data=self.payload)
        update.is_valid(raise_exception=True)
        with self.assertRaises(PermissionDenied):
            adjust_balance(operator_id=self.admin.pk, **update.validated_data)
        self.client.force_login(get_user_model().objects.create_superuser("reconciliation-admin"))
        self.assertEqual(self.client.get(self.url, self.scope).json()["results"], [original.json()])
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(ShopBalanceAdjustment.objects.get().operator_id, self.admin.pk)
        self.assertEqual(ShopLedgerEntry.objects.get().amount_sun, 20_000_001)
        self.assertEqual(ShopAccount.objects.get().trx_balance_sun, 20_000_001)

    def test_order_capability_alone_is_insufficient_for_history_or_adjustment(self):
        with patch("botcore.api.operator_access.backoffice_user_capabilities", return_value=frozenset({"commerce.orders"})):
            self.assertEqual(self.client.get(self.url, self.scope).status_code, 403)
            self.assertEqual(self.post().status_code, 403)
        self.assert_unchanged()

    def test_only_staff_superusers_can_inspect_or_change_balances_and_modules_are_enforced(self):
        self.client.logout()
        self.assertEqual(self.post().status_code, 401)
        with override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=False, DEBUG=True):
            self.assertTrue(self.client.get(reverse("backoffice-session")).json()["local_access"])
            self.assertEqual(self.post().status_code, 401)
            self.assertEqual(self.client.get(self.url, self.scope).status_code, 401)
        reviewer = get_user_model().objects.create_user("reviewer", is_staff=True)
        reviewer.groups.add(Group.objects.get(name=COMMERCE_REVIEWER_GROUP))
        self.client.force_login(reviewer)
        self.assertEqual(self.post().status_code, 403)
        self.assertEqual(self.client.get(self.url, self.scope).status_code, 403)
        self.client.force_login(self.admin)
        ModuleSwitch.objects.create(key="directory", enabled=False)
        self.assertEqual(self.client.get(self.url, self.scope).status_code, 200)
        switch = ModuleSwitch.objects.create(key="commerce", enabled=False)
        self.assertEqual(self.post().status_code, 403)
        self.assertEqual(self.client.get(self.url, self.scope).status_code, 403)
        self.assertNotIn("balance_version", self.directory())
        switch.delete()
        self.assertEqual(self.directory()["balance_version"], self.payload["balance_version"])
        csrf = APIClient(enforce_csrf_checks=True)
        csrf.force_login(self.admin)
        self.assertEqual(csrf.post(self.url, self.payload, format="json").status_code, 403)
        self.admin.is_staff = False
        self.admin.save(update_fields=["is_staff"])
        self.assertEqual(self.post().status_code, 403)
        with self.assertRaises(PermissionDenied):
            adjust_balance(
                bot=self.bot.pk, user=self.user.pk, telegram_bot_id=self.bot.telegram_id,
                operator_id=self.admin.pk, currency="TRX", expected_balance=0,
                target_balance=1, balance_version=self.payload["balance_version"], reason="权限复查",
                request_id=uuid4(), telegram_user_id=self.user.telegram_id,
            )
        self.assert_unchanged()

    def test_strict_input_and_scope_no_global_listing(self):
        for bad in ("-1", "9223372036854.775808", "0.0000001", "1e3", " 1", "1\n", None, True, 2, 2.1):
            for field in ("target_balance", "expected_balance"):
                with self.subTest(field=field, value=bad):
                    self.assertEqual(self.post(**{field: bad}).status_code, 400)
        for changes in (
            {"unexpected": "x"}, {"reason": " "}, {"reason": "多\n行"}, {"reason": "长" * 201},
            {"target_balance": "0.00"}, {"request_id": "bad"}, {"currency": "CNY"}, {"bot": True},
            {"user": "1"}, {"telegram_bot_id": self.bot.telegram_id}, {"telegram_user_id": "0"},
            {"telegram_user_id": str(2**63)}, {"balance_version": "bad"},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.post(**changes).status_code, 400)
        self.assertEqual(self.client.post(self.url, [], format="json").status_code, 400)
        self.assertEqual(self.client.post(self.url, self.payload, format="multipart").status_code, 415)
        self.assertEqual(self.client.get(self.url).status_code, 400)
        self.assertEqual(self.client.get(self.url, {**self.scope, "bot": [1, 2]}).status_code, 400)
        self.assertEqual(self.client.get(self.url, {**self.scope, "q": 1}).status_code, 400)
        self.assert_unchanged()

    def test_bot_identity_and_relationship_are_verified_again_at_write_and_history_time(self):
        other = TelegramBot.objects.create(name="另一个机器人", telegram_id=33)
        self.assertEqual(self.post(bot=other.pk, telegram_bot_id="33").status_code, 404)
        self.assertEqual(self.post(telegram_user_id="55").status_code, 404)
        for field in ("is_active", "is_bot"):
            setattr(self.user, field, not getattr(self.user, field))
            self.user.save(update_fields=[field])
            self.assertIsNone(self.directory()["balance_version"])
            self.assertEqual(self.post().status_code, 409)
            setattr(self.user, field, not getattr(self.user, field))
            self.user.save(update_fields=[field])
        self.link.private_telegram_bot_id = 33
        self.link.save(update_fields=["private_telegram_bot_id"])
        self.assertIsNone(self.directory()["balance_version"])
        self.assertEqual(self.post().status_code, 409)
        self.assert_unchanged()
        self.link.private_telegram_bot_id = self.bot.telegram_id
        self.link.save(update_fields=["private_telegram_bot_id"])
        self.assertEqual(self.post().status_code, 201)
        TelegramBot.objects.filter(pk=self.bot.pk).update(telegram_id=44)
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(self.client.get(self.url, self.scope).status_code, 404)
        self.assertEqual(self.client.get(self.url, {**self.scope, "telegram_bot_id": "44"}).json()["count"], 0)
        self.assertEqual(ShopAccount.objects.count(), 1)

    def test_failures_roll_back_account_entry_and_audit_together(self):
        for manager in (ShopLedgerEntry.objects, ShopBalanceAdjustment.objects):
            with self.subTest(table=manager.model), patch.object(manager, "create", side_effect=RuntimeError("模拟失败")):
                with self.assertRaises(RuntimeError):
                    self.post()
                self.assert_unchanged()
        account = ShopAccount.objects.create(bot=self.bot, user=self.user, telegram_bot_id=self.bot.telegram_id)
        with patch.object(ShopAccount, "save", side_effect=RuntimeError("模拟余额写入失败")), self.assertRaises(RuntimeError):
            self.post()
        account.refresh_from_db()
        self.assertEqual(account.trx_balance_sun, 0)
        self.assertFalse(ShopLedgerEntry.objects.exists())
        self.assertFalse(ShopBalanceAdjustment.objects.exists())
        OperationLogSettings.objects.update_or_create(pk=1, defaults={"operation_log_enabled": False})
        self.assertEqual(self.post().status_code, 201)
        self.assertEqual(ShopBalanceAdjustment.objects.get().reason, self.payload["reason"])
        self.assertFalse(OperationLog.objects.filter(resource="shop-balances", status_code=201).exists())
        with self.assertRaises(IntegrityError), transaction.atomic():
            ShopLedgerEntry.objects.filter(kind="adjust").update(amount_sun=0)

    def test_private_statement_only_shows_signed_amount_and_public_order_number(self):
        order = self.post().json()
        profile = TelegramBotButton.objects.create(bot=self.bot, text="个人中心", module="profile")
        transport = Mock(spec=TelegramTransport)
        transport.telegram_bot_id = self.bot.telegram_id
        update = {"update_id": 1, "callback_query": {
            "id": "adjustment-1", "from": {"id": self.user.telegram_id}, "data": f"w:p:{profile.pk}:ledger:1",
            "message": {"chat": {"type": "private", "id": self.user.telegram_id}},
        }}
        self.assertEqual(handle_update(update, transport, self.bot).replies_sent, 1)
        reply = transport.send_message.call_args.kwargs["text"]
        self.assertIn("余额调整  +20.000001 TRX", reply)
        self.assertIn("调整单号：" + UUID(order["public_id"]).hex, reply)
        for value in (self.admin.username, self.payload["reason"], self.payload["request_id"]):
            self.assertNotIn(value, reply)


class BalanceAdjustmentConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("adjustment-worker")
        self.bot = TelegramBot.objects.create(name="并发调账", telegram_id=200)
        self.user = TelegramUser.objects.create(telegram_id=201)
        TelegramBotUser.objects.create(bot=self.bot, user=self.user)
        self.command = {
            "bot": self.bot.pk, "user": self.user.pk, "telegram_bot_id": 200, "telegram_user_id": 201,
            "operator_id": self.admin.pk, "currency": "USDT", "reason": "并发核对",
            "expected_balance": 0, "target_balance": 1, "request_id": uuid4(),
            "balance_version": wallet_version(ShopOwner(self.bot.pk, 200, 201), 0, 0, None),
        }

    def parallel(self, second):
        ready = Barrier(2, timeout=15)

        def submit(payload):
            try:
                ready.wait()
                for attempt in range(10):
                    try:
                        return adjust_balance(**payload)[1]
                    except AdjustmentConflict:
                        return "conflict"
                    except OperationalError as error:
                        if "locked" not in str(error) or attempt == 9:
                            raise
                        time.sleep(0.02)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, (self.command, second)))
        self.assertEqual(ShopBalanceAdjustment.objects.count(), 1)
        self.assertEqual(ShopLedgerEntry.objects.get().amount_sun, ShopAccount.objects.get().usdt_balance_sun)
        return results

    def test_concurrent_duplicate_commits_once(self):
        self.assertCountEqual(self.parallel(self.command.copy()), [True, False])

    def test_competing_operators_cannot_overwrite_each_other(self):
        other = get_user_model().objects.create_superuser("second-worker")
        second = {**self.command, "operator_id": other.pk, "target_balance": 2, "request_id": uuid4()}
        self.assertCountEqual(self.parallel(second), [True, "conflict"])

    def independent_requests(self):
        other = get_user_model().objects.create_superuser("other-worker")
        bot = TelegramBot.objects.create(name="另一商城", telegram_id=300)
        user = TelegramUser.objects.create(telegram_id=301)
        TelegramBotUser.objects.create(bot=bot, user=user)
        requests = []
        for operator, shop, target in ((self.admin, self.bot, self.user), (other, bot, user)):
            client = APIClient()
            client.force_login(operator)
            owner = ShopOwner(shop.pk, shop.telegram_id, target.telegram_id)
            account = ShopAccount.objects.create(
                bot=shop, telegram_bot_id=shop.telegram_id, user=target, usdt_balance_sun=7,
            )
            requests.append((client, account, {
                "bot": shop.pk, "user": target.pk, "telegram_bot_id": str(shop.telegram_id),
                "telegram_user_id": str(target.telegram_id), "request_id": str(self.command["request_id"]),
                "currency": "USDT", "expected_balance": "0.000007", "target_balance": "0.00001",
                "balance_version": wallet_version(owner, 0, 7, None), "reason": "跨商城并发核对",
            }))
        return requests

    def assert_one_commit(self, requests, responses):
        self.assertCountEqual([response.status_code for response in responses], [201, 409])
        entry = ShopLedgerEntry.objects.get()
        order = ShopBalanceAdjustment.objects.get()
        self.assertEqual((order.request_id, order.ledger_id, entry.amount_sun), (self.command["request_id"], entry.pk, 3))
        for (_, account, _), response in zip(requests, responses, strict=True):
            account.refresh_from_db()
            if response.status_code == 201:
                self.assertEqual(response.json()["public_id"], str(order.public_id))
                self.assertEqual((account.usdt_balance_sun, entry.account_id), (10, account.pk))
            else:
                self.assertIn("请求编号", response.json()["detail"])
                self.assertEqual(account.usdt_balance_sun, 7)
                self.assertFalse(account.ledger_entries.exists())

    def test_different_bots_and_operators_compete_for_one_request_id(self):
        requests = self.independent_requests()
        ready = Barrier(2, timeout=15)
        url = reverse("shop-balance-adjustment-list")

        def submit(item):
            client, _, payload = item
            try:
                ready.wait()
                for attempt in range(10):
                    response = client.post(url, payload, format="json")
                    # SQLite 写锁竞争只允许原样重试，最终须拿到请求号冲突，不能把锁冲突当作通过。
                    if response.status_code != 409 or "账户正在更新" not in response.json()["detail"] or attempt == 9:
                        return response
                    time.sleep(0.02)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assert_one_commit(requests, list(pool.map(submit, requests)))

    def test_unique_collision_rolls_back_savepoint_before_rechecking_request(self):
        requests = self.independent_requests()
        (first, _, original), (second, _, competing) = requests
        url = reverse("shop-balance-adjustment-list")
        created = first.post(url, original, format="json")
        orders = ShopBalanceAdjustment.objects
        # 只模拟初查时尚无原单。插入仍触发真实唯一约束，回查必须在保存点回滚后成功。
        with (
            patch.object(orders, "select_related", return_value=orders.none()),
            patch.object(orders, "create", wraps=orders.create) as insert,
            patch.object(orders, "filter", wraps=orders.filter) as recheck,
        ):
            refused = second.post(url, competing, format="json")
        insert.assert_called_once()
        recheck.assert_called_once_with(request_id=self.command["request_id"])
        self.assert_one_commit(requests, [created, refused])
