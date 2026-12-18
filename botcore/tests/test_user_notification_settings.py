"""用同一组用户和假更新验证后台与机器人共享通知参数。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import Mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from botcore.api.operator_access import OPERATOR_GROUP
from botcore.bot.transport import TelegramTransport
from botcore.bot.updates import handle_update
from botcore.models import (
    OperationLog, TelegramBot, TelegramBotButton, TelegramBotUser, TelegramUser, TronAddress, TronSubscription,
)
from botcore.private_notices.models import NoticePreference, PrivateConnection
from botcore.private_notices.switches import allows
from botcore.tron.addresses import hex_to_address


class UserNotificationSettingsTests(TestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="通知测试", enabled=True, telegram_id=511, welcome_enabled=False)
        self.user = TelegramUser.objects.create(telegram_id=2**60 + 79)
        TelegramBotUser.objects.create(bot=self.bot, user=self.user, private_seen=True)
        self.path = f"/api/users/{self.user.pk}/notification-settings/"
        self.url = f"{self.path}?bot={self.bot.pk}"
        self.client = APIClient()
        self.transport = Mock(spec=TelegramTransport)
        self.transport.telegram_bot_id = self.bot.telegram_id

    def subscribe(self, *, user=None, identity=511, address="22", **values):
        return TronSubscription.objects.create(
            bot=self.bot, telegram_bot_id=identity, user=user or self.user,
            address=TronAddress.objects.get_or_create(address=hex_to_address("41" + address * 20))[0],
            remark="私有备注", **values,
        )

    def read(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()

    def save(self, state, *, status=200, **changes):
        response = self.client.patch(self.url, {"revision": state["revision"], **changes}, format="json")
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def interact(self, number, *, text=None, callback=None):
        owner = self.user.telegram_id
        message = {"chat": {"type": "private", "id": owner}, "message_id": number}
        sender = {"id": owner, "is_bot": False}
        update = {"update_id": number}
        if text:
            update["message"] = {**message, "from": sender, "text": text}
        else:
            update["callback_query"] = {"id": f"click-{number}", "message": message, "from": sender, "data": callback}
        self.transport.send_message.reset_mock()
        handle_update(update, self.transport, self.bot)
        return self.transport.send_message.call_args.kwargs

    @staticmethod
    def key(menu, label):
        return next(
            button["callback_data"] for row in menu["reply_markup"]["inline_keyboard"]
            for button in row if label in button["text"]
        )

    def test_defaults_no_read_side_effects_and_switches_in_both_directions(self):
        initial = self.read()
        self.assertEqual(initial["subscriptions"], [])
        self.assertEqual(initial["switches"], dict.fromkeys(
            ("transfer", "trc10", "resource", "authorization", "permission", "usdt_freeze", "private"), True,
        ))
        self.assertFalse(NoticePreference.objects.exists())
        menu = self.interact(1, text="/notifications")
        old_button = self.key(menu, "TRX")
        updated = self.save(initial, switches={"usdt_freeze": False, "resource": False})
        self.assertFalse(updated["switches"]["usdt_freeze"])
        self.assertEqual(self.read(), updated)
        self.assertIn("失效", self.interact(2, callback=old_button)["text"])
        menu = self.interact(3, text="/notifications")
        self.assertIn("🔕 USDT 冻结", str(menu["reply_markup"]))
        before = timezone.now()
        self.interact(4, callback=self.key(menu, "冻结"))
        self.save(updated, switches={"transfer": False}, status=409)
        self.assertTrue(self.read()["switches"]["usdt_freeze"])
        rules = NoticePreference.objects.get().rules
        self.assertFalse(allows(rules, "usdt_freeze", before))
        self.assertTrue(allows(rules, "usdt_freeze", timezone.now() + timedelta(seconds=1)))
        self.assertNotIn("transfer", rules)
        self.assertEqual(rules["resource"], "off")

    def test_private_cancel_and_noop_keep_consent_and_activation_time(self):
        account = PrivateConnection.objects.create(
            bot=self.bot, telegram_bot_id=511, owner_id=self.user.telegram_id, connection_hash="1" * 64, active=True,
        )
        channel = account.channels.create(channel="email", target="不可回显", enabled=True, mode="summary")
        task = channel.deliveries.create(revision=channel.revision, body="不可回显")
        manual = channel.deliveries.create(revision=channel.revision, body="本人主动测试", is_test=True)
        off = self.save(self.read(), switches={"private": False})
        task.refresh_from_db()
        self.assertEqual((task.status, task.body), ("cancelled", ""))
        before = timezone.now()
        on = self.save(off, switches={"private": True})
        self.assertNotIn("不可回显", str(on))
        rules = NoticePreference.objects.get().rules
        self.assertFalse(allows(rules, "private", before))
        fresh = channel.deliveries.create(revision=channel.revision, body="新消息")
        self.assertEqual(on, self.save(on, switches={"private": True}))
        self.save(off, switches={"private": True}, status=409)
        self.assertEqual(NoticePreference.objects.get().rules, rules)
        manual.refresh_from_db()
        self.assertEqual((manual.status, manual.body), ("pending", "本人主动测试"))
        fresh.refresh_from_db()
        channel.refresh_from_db()
        self.assertEqual((fresh.status, channel.enabled, channel.mode), ("pending", True, "summary"))
        self.assertEqual(OperationLog.objects.first().resource, "settings")

    def test_thresholds_exact_roundtrip_and_bot_edit_blocks_old_form(self):
        entry = self.subscribe(transfer_started_at=timezone.now(), energy_threshold=200)
        button = TelegramBotButton.objects.create(bot=self.bot, module="tron_monitor", text="地址监控")
        form = self.read()
        self.assertNotIn("私有备注", str(form))
        row = form["subscriptions"][0]
        self.assertEqual((row["trx_threshold"], row["energy_threshold"]), ("1", "200"))
        high = str(2**63 - 1)
        patch = {
            "id": entry.pk, "trx_threshold": "0.000001", "usdt_threshold": "9223372036854.775807",
            "energy_threshold": "0", "bandwidth_threshold": high,
            "resource_enabled": True, "incoming_only": True,
        }
        saved = self.save(form, subscriptions=[patch], switches={"trc10": False})
        self.assertEqual(saved["subscriptions"][0], {**row, **patch})
        self.assertEqual(saved, self.read())
        original_start = entry.transfer_started_at
        entry.refresh_from_db()
        self.assertEqual(entry.transfer_started_at, original_start)
        self.assertEqual((entry.trx_threshold_sun, entry.usdt_threshold_sun, entry.remark), (1, 2**63 - 1, "私有备注"))
        home = self.interact(1, text="/notifications")
        self.assertEqual(self.key(home, "地址管理"), f"module:{button.pk}:tron_monitor:addresses")
        addresses = self.interact(2, callback=self.key(home, "监听阈值设置"))
        metrics = self.interact(3, callback=self.key(addresses, "私有备注"))
        self.assertIn("0.000001", metrics["text"])
        self.interact(4, callback=self.key(metrics, "TRX"))
        self.interact(5, text="2.125")
        self.save(saved, subscriptions=[{"id": entry.pk, "trx_threshold": "5"}], status=409)
        current = self.read()
        self.assertEqual(current["subscriptions"][0]["trx_threshold"], "2.125")
        paused = self.save(current, subscriptions=[{"id": entry.pk, "transfer_enabled": False}])
        self.assertFalse(paused["subscriptions"][0]["transfer_enabled"])
        self.assertTrue(paused["subscriptions"][0]["resource_enabled"])

    def test_only_matching_threshold_draft_expires_after_admin_edit(self):
        entry = self.subscribe()
        button = TelegramBotButton.objects.create(bot=self.bot, module="tron_monitor", text="地址监控")
        prompt = f"mon:{button.pk}:trx:{entry.pk}"
        self.interact(1, callback=prompt)
        state = self.save(self.read(), subscriptions=[{"id": entry.pk, "trx_threshold": "2.1"}])
        self.assertIn("失效", self.interact(2, text="3")["text"])
        self.assertEqual(state, self.read())
        self.interact(3, callback=prompt)
        self.save(state, subscriptions=[{"id": entry.pk, "energy_threshold": "7"}])
        self.assertIn("已更新", self.interact(4, text="3")["text"])
        entry.refresh_from_db()
        self.assertEqual((entry.trx_threshold_sun, entry.energy_threshold), (3_000_000, 7))

    def test_membership_identity_and_subscription_ids_are_scoped(self):
        other = TelegramUser.objects.create(telegram_id=77)
        other_bot = TelegramBot.objects.create(name="其他机器人", telegram_id=622)
        unrelated = self.subscribe(user=other)
        historical = self.subscribe(identity=699)
        NoticePreference.objects.create(bot=self.bot, telegram_bot_id=699, owner_id=self.user.telegram_id,
                                        rules={"transfer": "off"})
        state = self.read()
        self.assertTrue(state["switches"]["transfer"])
        self.assertEqual(state["subscriptions"], [])
        for entry in (unrelated, historical):
            self.save(state, subscriptions=[{"id": entry.pk, "incoming_only": True}], status=404)
        for url in (f"{self.path}?bot={other_bot.pk}", f"/api/users/{other.pk}/notification-settings/?bot={self.bot.pk}"):
            self.assertEqual(self.client.get(url).status_code, 404)
        for query in ("", "?bot=0", "?bot=abcd", "?bot=1&bot=1"):
            self.assertEqual(self.client.get(self.path + query).status_code, 400)
        self.bot.telegram_id = 699
        self.bot.save()
        self.save(state, switches={"resource": False}, status=409)
        self.assertFalse(self.read()["switches"]["transfer"])
        self.bot.telegram_id = None
        self.bot.save()
        self.assertEqual(self.client.get(self.url).status_code, 400)

    def test_strict_patch_rejects_invalid_controls_and_rolls_back_partial_changes(self):
        first = self.subscribe()
        second = self.subscribe(address="33")
        second.address.enabled = False
        second.address.save()
        snapshot = self.read()
        valid = {"id": first.pk, "transfer_enabled": True}
        for payload in (
            {}, {"rules": {}}, {"switches": {"private": "false"}}, {"switches": {"fake": True}},
            {"switches": {"transfer": 0}}, {"switches": {"private": None}},
            {"subscriptions": [valid, valid]}, {"subscriptions": [{"id": first.pk}]},
            *({"subscriptions": [{**valid, key: value}]} for key, value in (
                ("address", "other"), ("remark", ""), ("energy_threshold", 123), ("energy_threshold", "-1"),
                ("bandwidth_threshold", str(2**63)), ("transfer_enabled", 1), ("incoming_only", "true"),
                ("trx_threshold", "1.0000001"), ("usdt_threshold", "0"), ("trx_threshold", "9223372036854.775808"),
            )),
            {"switches": {"transfer": False}, "subscriptions": [valid, {"id": second.pk, "resource_enabled": True}]},
        ):
            with self.subTest(payload=payload):
                self.save(snapshot, status=400, **payload)
        self.assertEqual(self.read(), snapshot)
        self.assertFalse(NoticePreference.objects.exists())

    @override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
    def test_permissions_and_csrf_protect_user_preferences(self):
        client = APIClient(enforce_csrf_checks=True)
        self.assertEqual(client.get(self.url).status_code, 401)
        operator = get_user_model().objects.create_user("operator")
        operator.groups.add(Group.objects.get_or_create(name=OPERATOR_GROUP)[0])
        self.client.force_login(operator)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.patch(self.url, {}, format="json").status_code, 403)
        client.force_login(get_user_model().objects.create_superuser("admin"))
        self.assertEqual(client.get(self.url).status_code, 200)
        self.assertEqual(client.patch(self.url, {}, format="json").status_code, 403)


@override_settings(DEBUG=True, BOT_BACKOFFICE_REQUIRE_AUTH=False, ALLOWED_HOSTS=["127.0.0.1"])
class NotificationConcurrencyTests(TransactionTestCase):
    def test_two_submissions_of_same_revision_commit_once(self):
        bot = TelegramBot.objects.create(name="并发测试", telegram_id=511)
        user = TelegramUser.objects.create(telegram_id=99)
        TelegramBotUser.objects.create(bot=bot, user=user)
        url = f"/api/users/{user.pk}/notification-settings/?bot={bot.pk}"
        revision = APIClient(HTTP_HOST="127.0.0.1").get(url).json()["revision"]
        ready = Barrier(2, timeout=10)

        def submit(category):
            try:
                client = APIClient(HTTP_HOST="127.0.0.1")
                ready.wait()
                response = client.patch(url, {"revision": revision, "switches": {category: False}}, format="json")
                return response.status_code, category
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = dict(pool.map(submit, ("transfer", "resource")))
        self.assertEqual(set(outcomes), {200, 409})
        self.assertEqual(NoticePreference.objects.get().rules, {outcomes[200]: "off"})
