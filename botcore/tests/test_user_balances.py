"""验证用户目录按权限展示当前机器人的商城余额。"""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient

from botcore.api.operator_access import COMMERCE_REVIEWER_GROUP, OPERATOR_GROUP
from botcore.commerce.models import ShopAccount
from botcore.models import TelegramBot, TelegramBotUser, TelegramUser


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True, ALLOWED_HOSTS=["127.0.0.1"])
class UserBalanceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("directory-admin")
        cls.bot = TelegramBot.objects.create(name="商城", telegram_id=9_007_199_254_740_995)
        cls.user = TelegramUser.objects.create(telegram_id=9_007_199_254_740_993)
        TelegramBotUser.objects.create(bot=cls.bot, user=cls.user)
        ShopAccount.objects.create(
            bot=cls.bot, telegram_bot_id=cls.bot.telegram_id, user=cls.user,
            trx_balance_sun=1, usdt_balance_sun=9_007_199_254_740_993,
        )
        cls.collection = reverse("telegram-user-list")
        cls.detail = reverse("telegram-user-detail", args=[cls.user.pk])

    def setUp(self):
        self.client = APIClient(HTTP_HOST="127.0.0.1")
        self.client.force_login(self.admin)

    def test_only_current_bot_identity_and_user_wallet_is_shown(self):
        other = TelegramBot.objects.create(name="商城", telegram_id=202)
        TelegramBotUser.objects.create(bot=other, user=self.user)
        ShopAccount.objects.create(bot=self.bot, telegram_bot_id=202, user=self.user, trx_balance_sun=111)
        ShopAccount.objects.create(bot=other, telegram_bot_id=202, user=self.user, trx_balance_sun=2_500_000)
        for bot, trx, usdt in ((self.bot, "0.000001", "9007199254.740993"), (other, "2.5", "0")):
            with self.subTest(bot=bot.pk):
                response = self.client.get(self.collection, {"bot": bot.pk, "search": str(self.user.telegram_id)})
                self.assertEqual(response.json()["count"], 1)
                row, = response.json()["results"]
                self.assertEqual((row["trx_balance"], row["usdt_balance"]), (trx, usdt))
                self.assertEqual(row["telegram_bot_id"], str(bot.telegram_id))
                self.assertTrue(row["balance_version"])
                self.assertEqual(self.client.get(self.detail, {"bot": bot.pk}).json(), row)
                self.assertIn("no-store", response["Cache-Control"])

        TelegramBot.objects.filter(pk=self.bot.pk).update(telegram_id=None)
        row = self.client.get(self.detail, {"bot": self.bot.pk}).json()
        self.assertIsNone(row["trx_balance"])
        self.assertIsNone(row["usdt_balance"])
        self.assertIsNone(row["telegram_bot_id"])
        self.assertIsNone(row["balance_version"])

    def test_new_users_have_zero_balance_without_new_accounts_or_additional_queries(self):
        with CaptureQueriesContext(connection) as single:
            self.client.get(self.collection, {"bot": self.bot.pk})
        for telegram_id in range(1, 6):
            user = TelegramUser.objects.create(telegram_id=telegram_id)
            TelegramBotUser.objects.create(bot=self.bot, user=user)
        with self.assertNumQueries(len(single)):
            data = self.client.get(self.collection, {"bot": self.bot.pk, "ordering": "telegram_id"}).json()
        self.assertEqual(data["count"], 6)
        for row in data["results"][:-1]:
            self.assertEqual((row["trx_balance"], row["usdt_balance"]), ("0", "0"))
        self.assertEqual(ShopAccount.objects.count(), 1)

    def assert_wallet_omitted(self, **params):
        with CaptureQueriesContext(connection) as queries:
            row, = self.client.get(self.collection, params).json()["results"]
            self.assertEqual(self.client.get(self.detail, params).json(), row)
        self.assertNotIn("trx_balance", row)
        self.assertNotIn("usdt_balance", row)
        self.assertNotIn("telegram_bot_id", row)
        self.assertNotIn("balance_version", row)
        self.assertFalse(any(ShopAccount._meta.db_table in query["sql"] for query in queries))

    def test_global_directory_and_non_financial_roles_never_read_balances(self):
        self.assert_wallet_omitted()
        operator = get_user_model().objects.create_user("operator", is_staff=True)
        operator.groups.add(Group.objects.get(name=OPERATOR_GROUP))
        self.client.force_login(operator)
        self.assert_wallet_omitted(bot=self.bot.pk)
        operator.groups.add(Group.objects.get(name=COMMERCE_REVIEWER_GROUP))
        self.assert_wallet_omitted(bot=self.bot.pk)
        self.admin.is_staff = False
        self.admin.save(update_fields=["is_staff"])
        self.client.force_login(self.admin)
        self.assert_wallet_omitted(bot=self.bot.pk)
        self.client.logout()
        with override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=False, DEBUG=True):
            self.assert_wallet_omitted(bot=self.bot.pk)
