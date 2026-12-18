"""使用假传输验证 Telegram 私聊订阅与更新重放。"""

from datetime import timedelta
from itertools import count
from unittest.mock import Mock

from django.test import TestCase
from django.utils import timezone

from botcore.bot.transport import TelegramTransport
from botcore.bot.updates import handle_update
from botcore.models import (
    TelegramBot,
    TelegramBotButton,
    TelegramUpdateReceipt,
    TelegramUser,
    TronAddress,
    TronAlert,
    TronNotification,
    TronSubscription,
    TronSubscriptionDraft,
)
from botcore.tron.addresses import hex_to_address
from botcore.tron.notification_events import build_resource_notifications
from botcore.tron.subscription_settings import apply_subscription_changes


class TronSubscriptionMenuTests(TestCase):
    ADDRESS = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"
    SECOND_ADDRESS = hex_to_address("41" + "22" * 20)
    USER_ID = 42

    def setUp(self):
        self.bot = TelegramBot.objects.create(
            name="订阅测试机器人", telegram_id=123, enabled=True, welcome_enabled=False,
        )
        self.button = TelegramBotButton.objects.create(
            bot=self.bot, text="地址监听", module=TelegramBotButton.Module.TRON_MONITOR,
        )
        self.transport = self.fake_transport(self.bot.telegram_id)
        self.update_ids = count(1)

    def fake_transport(self, bot_id):
        transport = Mock(spec=TelegramTransport)
        transport.telegram_bot_id = bot_id
        return transport

    def callback(self, data, *, user_id=USER_ID):
        update_id = next(self.update_ids)
        return {
            "update_id": update_id,
            "callback_query": {
                "id": f"subscription-click-{update_id}",
                "data": data,
                "from": {"id": user_id, "is_bot": False},
                "message": {"message_id": 1, "chat": {"id": user_id, "type": "private"}},
            },
        }

    def message(self, text, *, user_id=USER_ID, chat_type="private", chat_id=None):
        return {
            "update_id": next(self.update_ids),
            "message": {
                "from": {"id": user_id, "is_bot": False},
                "chat": {"id": user_id if chat_id is None else chat_id, "type": chat_type},
                "text": text,
            },
        }

    def action(self, action, *, user_id=USER_ID):
        return self.callback(f"module:{self.button.pk}:tron_monitor:{action}", user_id=user_id)

    def process(self, update, *, transport=None, bot=None):
        return handle_update(update, transport or self.transport, bot or self.bot)

    def last_reply(self):
        return self.transport.send_message.call_args.kwargs

    def choose(self, label, *, user_id=USER_ID):
        rows = self.last_reply()["reply_markup"]["inline_keyboard"]
        controls = {entry["text"]: entry["callback_data"] for row in rows for entry in row}
        self.assertIn(label, controls)
        return self.callback(controls[label], user_id=user_id)

    def draft(self, *, user_id=USER_ID):
        return TronSubscriptionDraft.objects.get(bot=self.bot, telegram_bot_id=123, telegram_user_id=user_id)

    def subscription(self, address_value, *, user_id=USER_ID, active=True):
        user, _ = TelegramUser.objects.get_or_create(telegram_id=user_id)
        address, _ = TronAddress.objects.get_or_create(address=address_value)
        return TronSubscription.objects.create(
            bot=self.bot, telegram_bot_id=self.bot.telegram_id, user=user, address=address,
            transfer_started_at=timezone.now() if active else None,
        )

    def test_new_address_subscription_and_reply_commit_together_and_replay(self):
        self.process(self.action("transfer"))
        self.assertEqual(self.draft().action, "transfer")
        address_input = self.message(self.ADDRESS)
        self.transport.send_message.side_effect = TimeoutError

        with self.assertRaises(TimeoutError):
            self.process(address_input)

        subscription = TronSubscription.objects.select_related("user", "address").get()
        self.assertEqual(subscription.bot, self.bot)
        self.assertEqual(subscription.telegram_bot_id, self.bot.telegram_id)
        self.assertEqual(subscription.user.telegram_id, self.USER_ID)
        self.assertEqual(subscription.address.address, self.ADDRESS)
        self.assertTrue(subscription.address.enabled)
        self.assertFalse(subscription.address.admin_managed)
        self.assertEqual((subscription.energy_threshold, subscription.bandwidth_threshold), (1, 1))
        self.assertIsNotNone(subscription.transfer_started_at)
        self.assertIsNone(subscription.resource_started_at)
        self.assertFalse(TronSubscriptionDraft.objects.exists())
        planned_reply = self.last_reply()
        receipt = TelegramUpdateReceipt.objects.get(bot=self.bot, update_id=address_input["update_id"])
        self.assertEqual(receipt.pending_replies, [planned_reply])

        self.transport.send_message.side_effect = None
        self.assertEqual(self.process(address_input).replies_sent, 1)
        self.assertEqual(self.last_reply(), planned_reply)
        self.assertEqual(self.process(address_input).replies_sent, 0)
        self.process(self.action("transfer"))
        self.process(self.message(self.ADDRESS))
        self.assertEqual(TronSubscription.objects.count(), 1)
        self.assertEqual(TronAddress.objects.count(), 1)
        self.assertEqual(TelegramUser.objects.get(telegram_id=self.USER_ID).message_count, 2)
        self.assertEqual(TronSubscription.objects.get().transfer_started_at, subscription.transfer_started_at)

    def test_replacement_draft_resumes_with_same_bot_and_keeps_invalid_input_pending(self):
        transfer_click = self.action("transfer")
        self.process(transfer_click)
        previous_nonce = self.draft().nonce
        self.process(self.action("resource"))
        resource_draft = self.draft()
        self.assertNotEqual(resource_draft.nonce, previous_nonce)
        self.assertEqual(resource_draft.action, "resource")
        self.assertEqual(self.process(transfer_click).replies_sent, 0)
        self.assertEqual(self.draft().nonce, resource_draft.nonce)

        self.process(self.message(self.ADDRESS[:-1] + "c"))
        self.assertFalse(TronSubscription.objects.exists())
        self.assertEqual(self.draft().nonce, resource_draft.nonce)
        self.assertIn("TRON", self.last_reply()["text"])
        new_transport = self.fake_transport(self.bot.telegram_id)
        self.assertEqual(self.process(self.message(f"  {self.ADDRESS}  "), transport=new_transport).replies_sent, 1)
        subscription = TronSubscription.objects.get()
        self.assertIsNone(subscription.transfer_started_at)
        self.assertIsNotNone(subscription.resource_started_at)
        self.assertFalse(TronSubscriptionDraft.objects.exists())

    def test_new_subscriptions_snapshot_defaults_once_at_address_creation(self):
        def change_defaults(energy, bandwidth):
            response = self.client.patch("/api/settings/", {
                "tron_default_energy_threshold": energy, "tron_default_bandwidth_threshold": bandwidth,
            }, content_type="application/json")
            self.assertEqual(response.status_code, 200)

        change_defaults(25, 45)
        self.process(self.action("transfer"))
        self.process(self.message(self.ADDRESS))
        first = TronSubscription.objects.get()
        self.assertEqual((first.energy_threshold, first.bandwidth_threshold), (25, 45))

        self.process(self.action("threshold"))
        self.process(self.message(self.ADDRESS))
        self.process(self.choose("能量变化"))
        self.process(self.message("150"))
        change_defaults("0", "9223372036854775807")
        for _ in range(2):
            self.process(self.action("resource"))
            self.process(self.message(self.ADDRESS))
        self.process(self.choose("管理这个地址"))
        self.process(self.choose("暂停资源监听"))
        self.process(self.choose("恢复资源监听"))
        first.refresh_from_db()
        self.assertIsNotNone(first.resource_started_at)
        self.assertEqual((first.energy_threshold, first.bandwidth_threshold), (150, 45))

        self.process(self.action("resource"))
        self.process(self.message(self.SECOND_ADDRESS))
        second = TronSubscription.objects.get(address__address=self.SECOND_ADDRESS)
        self.assertEqual((second.energy_threshold, second.bandwidth_threshold), (0, 2**63 - 1))
        self.assertEqual((second.usdt_threshold_sun, second.trx_threshold_sun), (1_000_000, 1_000_000))

    def test_new_resource_defaults_filter_individual_changes_in_the_same_sample(self):
        response = self.client.patch("/api/settings/", {
            "tron_default_energy_threshold": "0", "tron_default_bandwidth_threshold": "20",
        }, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.process(self.action("resource"))
        self.process(self.message(self.ADDRESS))
        subscription = TronSubscription.objects.get()
        for energy, bandwidth, expected_fields in (
            (100, 119, []),
            (99, 119, ["energy_available"]),
            (100, 80, ["bandwidth_available"]),
            (101, 120, ["energy_available", "bandwidth_available"]),
        ):
            with self.subTest(energy=energy, bandwidth=bandwidth):
                alert = TronAlert(
                    pk=1, address=subscription.address, alert_type=TronAlert.Type.RESOURCE_CHANGED,
                    previous_value={"energy_available": 100, "bandwidth_available": 100},
                    current_value={"energy_available": energy, "bandwidth_available": bandwidth},
                )
                notifications = build_resource_notifications(
                    alert, [subscription], previous_sampled_at=subscription.resource_started_at,
                    sampled_at=subscription.resource_started_at + timedelta(seconds=30),
                )
                self.assertEqual(
                    [item["resource_fields"] for item in notifications], [expected_fields] if expected_fields else [],
                )

    def test_resource_scope_shares_one_switch_without_changing_transfers(self):
        subscription = self.subscription(self.ADDRESS)
        transfer_started_at = subscription.transfer_started_at
        scope = "能量和带宽变化、账户权限变动、TRC20 合约授权及取消授权、TRC10 代币转入和转出"
        self.process(self.action("resource"))
        self.process(self.message(self.ADDRESS))
        self.assertIn("已开启资源监听", self.last_reply()["text"])
        self.assertIn(scope, self.last_reply()["text"])

        self.process(self.choose("管理这个地址"))
        self.assertIn("资源监听：开启", self.last_reply()["text"])
        self.assertIn(scope, self.last_reply()["text"])
        self.assertIn("暂停或恢复资源监听对以上各项同时生效", self.last_reply()["text"])
        self.process(self.choose("暂停资源监听"))
        subscription.refresh_from_db()
        self.assertIsNone(subscription.resource_started_at)
        self.assertIn("资源监听：暂停", self.last_reply()["text"])
        self.assertIn(scope, self.last_reply()["text"])
        self.process(self.choose("恢复资源监听"))
        subscription.refresh_from_db()
        self.assertIsNotNone(subscription.resource_started_at)
        self.assertEqual(subscription.transfer_started_at, transfer_started_at)
        self.assertEqual(TronSubscription.objects.count(), 1)

    def test_draft_isolated_by_user_chat_and_telegram_bot_identity(self):
        self.process(self.action("transfer"))
        source_draft = self.draft()
        other_bot = TelegramBot.objects.create(
            name="另一测试机器人", telegram_id=456, enabled=True, welcome_enabled=False,
        )
        wrong_contexts = (
            (self.message(self.ADDRESS, user_id=43), self.bot, self.transport),
            (self.message(self.ADDRESS, chat_type="supergroup", chat_id=-123), self.bot, self.transport),
            (self.message(self.ADDRESS, chat_id=43), self.bot, self.transport),
            (self.message(self.ADDRESS), self.bot, self.fake_transport(456)),
            (self.message(self.ADDRESS), other_bot, self.fake_transport(456)),
        )
        for update, bot, transport in wrong_contexts:
            with self.subTest(update=update["update_id"]):
                self.process(update, transport=transport, bot=bot)
                self.assertFalse(TronSubscription.objects.exists())
                self.assertEqual(self.draft().nonce, source_draft.nonce)

        self.process(self.message(self.ADDRESS))
        self.assertEqual(TronSubscription.objects.get().user.telegram_id, self.USER_ID)

    def test_cancel_expiry_and_disabled_button_keep_address_input_read_only(self):
        self.process(self.action("transfer"))
        initial_draft = self.draft()
        self.process(self.message(f"/monitor {self.ADDRESS}"))
        self.assertEqual(self.draft().nonce, initial_draft.nonce)
        self.process(self.message("/start"))
        self.assertFalse(TronSubscriptionDraft.objects.exists())

        self.process(self.action("transfer"))
        self.process(self.message("/cancel"))
        self.assertFalse(TronSubscriptionDraft.objects.exists())
        self.process(self.message(self.ADDRESS))
        self.assertFalse(TronSubscription.objects.exists())

        self.process(self.action("resource"))
        expired_at = timezone.now() - timedelta(seconds=1)
        TronSubscriptionDraft.objects.filter(pk=self.draft().pk).update(expires_at=expired_at)
        self.process(self.message(self.ADDRESS))
        self.assertFalse(TronSubscription.objects.exists())

        self.process(self.action("transfer"))
        TelegramBotButton.objects.filter(pk=self.button.pk).update(enabled=False)
        self.process(self.message(self.ADDRESS))
        self.assertFalse(TronSubscription.objects.exists())
        self.assertFalse(TronAddress.objects.exists())

    def test_disabled_monitor_parent_expires_draft_and_command_uses_other_valid_entries(self):
        parent = self.bot.buttons.create(module="menu", text="菜单", position=2)
        self.button.parent = parent
        self.button.save(update_fields=["parent"])
        self.process(self.action("transfer"))
        self.assertEqual(self.draft().button_id, self.button.pk)
        parent.enabled = False
        parent.save(update_fields=["enabled"])
        self.process(self.message("/monitor"))
        self.assertIn("未启用", self.last_reply()["text"])
        self.bot.buttons.create(module="tron_monitor", text="备用入口", position=3)
        self.process(self.message("/monitor"))
        self.assertIn("/monitor", self.last_reply()["text"])
        self.process(self.message(self.ADDRESS))
        self.assertIn("已失效", self.last_reply()["text"])
        self.assertFalse(TronSubscriptionDraft.objects.exists())
        self.assertFalse(TronSubscription.objects.exists())
        self.assertFalse(TronAddress.objects.exists())

    def test_monitor_command_limits_self_service_snapshots_to_the_private_owner(self):
        self.process(self.action("transfer"))
        self.process(self.message(self.ADDRESS))
        TronAddress.objects.filter(address=self.ADDRESS).update(
            status=TronAddress.Status.OK, balance_sun=2_500_000, last_checked_at=timezone.now(),
        )
        TronAddress.objects.create(
            address=self.SECOND_ADDRESS, status=TronAddress.Status.OK,
            balance_sun=3_500_000, last_checked_at=timezone.now(),
        )
        private_command = f"/monitor {self.ADDRESS}"
        self.process(self.message(private_command))
        self.assertIn("TRX：2.5", self.last_reply()["text"])

        unverified = self.message(private_command)
        unverified.pop("update_id")
        for update in (self.message(private_command, user_id=43), self.message(private_command, chat_id=43), unverified):
            with self.subTest(update=update):
                self.process(update)
                self.assertIn("没有可查询", self.last_reply()["text"])

        other_identity = self.fake_transport(456)
        self.process(self.message(private_command), transport=other_identity)
        self.assertIn("没有可查询", other_identity.send_message.call_args.kwargs["text"])
        self.process(self.message(f"/monitor {self.SECOND_ADDRESS}", user_id=43))
        self.assertIn("TRX：3.5", self.last_reply()["text"])

    def test_disabled_admin_address_stays_disabled_and_draft_accepts_another_address(self):
        address = TronAddress.objects.create(address=self.ADDRESS, enabled=False, admin_managed=True)
        self.process(self.action("transfer"))
        self.process(self.message(self.ADDRESS))
        address.refresh_from_db()
        self.assertFalse(address.enabled)
        self.assertTrue(address.admin_managed)
        self.assertFalse(TronSubscription.objects.exists())
        self.assertEqual(self.draft().action, "transfer")

        self.process(self.message(self.SECOND_ADDRESS))
        self.assertEqual(TronSubscription.objects.select_related("address").get().address.address, self.SECOND_ADDRESS)

    def test_quota_counts_paused_addresses_and_allows_another_kind_on_the_same_address(self):
        first = self.subscription(self.ADDRESS, active=False)
        for index in range(1, 10):
            self.subscription(hex_to_address(f"41{index:040x}"))

        self.process(self.action("transfer"))
        self.process(self.message(self.SECOND_ADDRESS))
        self.assertEqual(TronSubscription.objects.count(), 10)
        self.assertFalse(TronAddress.objects.filter(address=self.SECOND_ADDRESS).exists())

        self.process(self.action("resource"))
        self.process(self.message(self.ADDRESS))
        self.assertEqual(TronSubscription.objects.count(), 10)
        first.refresh_from_db()
        self.assertIsNone(first.transfer_started_at)
        self.assertIsNotNone(first.resource_started_at)

    def test_threshold_updates_only_selected_metric_of_own_subscription(self):
        subscription = self.subscription(self.ADDRESS)
        other = self.subscription(self.SECOND_ADDRESS, user_id=99)
        original_trx_threshold = subscription.trx_threshold_sun

        self.process(self.action("threshold"))
        self.assertNotIn(self.SECOND_ADDRESS, str(self.last_reply()))
        self.process(self.choose(self.ADDRESS))
        self.process(self.choose("USDT 转账"))
        initial_threshold = subscription.usdt_threshold_sun
        for invalid in ("0", "-1", "NaN", "Infinity", "0.0000001", "9223372036854.775808"):
            with self.subTest(invalid=invalid):
                self.process(self.message(invalid))
                subscription.refresh_from_db()
                self.assertEqual(subscription.usdt_threshold_sun, initial_threshold)
                self.assertEqual(self.draft().subscription, subscription)

        threshold_input = self.message("1.250001")
        self.assertEqual(self.process(threshold_input).replies_sent, 1)
        self.assertIn("已更新USDT 转账阈值为 1.250001", self.last_reply()["text"])
        self.assertEqual(self.process(threshold_input).replies_sent, 0)
        subscription.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(subscription.usdt_threshold_sun, 1_250_001)
        self.assertEqual(subscription.trx_threshold_sun, original_trx_threshold)
        self.assertEqual(other.usdt_threshold_sun, initial_threshold)
        self.assertFalse(TronSubscriptionDraft.objects.exists())

        self.process(self.action("threshold"))
        self.process(self.message(self.ADDRESS))
        self.assertIn("USDT 转账：1.250001", self.last_reply()["text"])
        self.process(self.choose("能量变化"))
        self.assertIn("任意非零变化", self.last_reply()["text"])
        self.process(self.message("1.5"))
        self.process(self.message("9223372036854775808"))
        subscription.refresh_from_db()
        self.assertEqual(subscription.energy_threshold, 1)
        self.process(self.message("0"))
        subscription.refresh_from_db()
        self.assertEqual(subscription.energy_threshold, 0)
        self.assertEqual(subscription.usdt_threshold_sun, 1_250_001)

    def test_threshold_menu_shows_current_values_and_prompt_refreshes_after_external_change(self):
        subscription = self.subscription(self.ADDRESS)
        TronSubscription.objects.filter(pk=subscription.pk).update(
            trx_threshold_sun=1, usdt_threshold_sun=2**63 - 1, energy_threshold=0, bandwidth_threshold=2**63 - 1,
        )
        self.process(self.action("addresses"))
        self.process(self.choose(self.ADDRESS))
        self.process(self.choose("设置阈值"))
        for expected in (
            "TRX 转账：0.000001", "USDT 转账：9223372036854.775807",
            "能量变化：0", "带宽变化：9223372036854775807",
        ):
            self.assertIn(expected, self.last_reply()["text"])

        TronSubscription.objects.filter(pk=subscription.pk).update(trx_threshold_sun=1_100_000)
        self.process(self.choose("TRX 转账"))
        self.assertIn("当前阈值：1.1", self.last_reply()["text"])
        self.process(self.message(".125"))
        self.assertIn("已更新TRX 转账阈值为 0.125", self.last_reply()["text"])
        subscription.refresh_from_db()
        self.assertEqual(subscription.trx_threshold_sun, 125_000)

    def test_combined_changes_write_once_and_refuse_to_resume_a_disabled_address(self):
        entry = self.subscription(self.ADDRESS)
        changes = {
            "transfer_enabled": False, "resource_enabled": True, "incoming_only": True,
            "usdt_threshold": 1, "bandwidth_threshold": 0,
        }
        entry.address.enabled = False
        entry.address.save(update_fields=["enabled"])
        with self.assertNumQueries(0), self.assertRaisesMessage(ValueError, "管理员停用"):
            apply_subscription_changes(entry, changes)
        self.assertIsNotNone(entry.transfer_started_at)
        self.assertIsNone(entry.resource_started_at)

        entry.address.enabled = True
        entry.address.save(update_fields=["enabled"])
        with self.assertNumQueries(1):
            apply_subscription_changes(entry, changes)
        started_at = entry.resource_started_at
        with self.assertNumQueries(0):
            apply_subscription_changes(entry, changes)
        entry.refresh_from_db()
        self.assertIsNone(entry.transfer_started_at)
        self.assertIsNotNone(started_at)
        self.assertEqual(entry.resource_started_at, started_at)
        self.assertTrue(entry.incoming_only)
        self.assertEqual((entry.usdt_threshold_sun, entry.bandwidth_threshold), (1, 0))

    def test_remark_from_new_address_appears_in_own_list_and_can_be_cleared(self):
        other = self.subscription(self.ADDRESS, user_id=99)
        self.process(self.action("transfer"))
        self.process(self.message(self.ADDRESS))
        self.process(self.choose("管理这个地址"))
        self.assertIn("备注：未设置", self.last_reply()["text"])

        self.process(self.choose("编辑备注"))
        self.process(self.message("  钱包 A_*  "))
        subscription = TronSubscription.objects.get(user__telegram_id=self.USER_ID)
        self.assertEqual(subscription.remark, "钱包 A_*")
        self.assertIn("备注：钱包 A_*", self.last_reply()["text"])
        self.assertNotIn("parse_mode", self.last_reply())
        self.assertFalse(TronSubscriptionDraft.objects.exists())

        self.process(self.action("addresses", user_id=99))
        self.assertNotIn("钱包 A_*", str(self.last_reply()))
        self.process(self.action("addresses"))
        self.process(self.choose(f"钱包 A_* · {self.ADDRESS[:8]}…{self.ADDRESS[-6:]}"))
        self.process(self.choose("编辑备注"))
        self.process(self.message("-"))
        self.assertIn("备注：未设置", self.last_reply()["text"])
        subscription.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(subscription.remark, "")
        self.assertEqual(other.remark, "")
        self.assertEqual(subscription.address.label, "")

    def test_remark_draft_validates_input_and_replays_only_the_reply(self):
        subscription = self.subscription(self.ADDRESS)
        self.process(self.action("addresses"))
        self.process(self.choose(self.ADDRESS))
        edit_remark = self.choose("编辑备注")
        forged = self.callback(edit_remark["callback_query"]["data"], user_id=99)
        self.process(forged)
        self.assertIn("不在你的监听列表", self.last_reply()["text"])
        self.assertFalse(TronSubscriptionDraft.objects.exists())

        self.process(edit_remark)
        draft = self.draft()
        self.process(self.message("https://api.day.app/synthetic-test-key"))
        self.assertIn("/bark", self.last_reply()["text"])
        self.assertEqual(self.draft().nonce, draft.nonce)
        for invalid in ("测" * 81, "跨\n行", "空\x00字节", "分\u2028行"):
            with self.subTest(invalid=invalid):
                self.process(self.message(invalid))
                self.assertIn("单行备注", self.last_reply()["text"])
                subscription.refresh_from_db()
                self.assertEqual(subscription.remark, "")
                self.assertEqual(self.draft().nonce, draft.nonce)

        remark = "测" * 80
        incoming = self.message(remark)
        self.transport.send_message.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.process(incoming)
        subscription.refresh_from_db()
        self.assertEqual(subscription.remark, remark)
        self.assertFalse(TronSubscriptionDraft.objects.exists())

        self.transport.send_message.side_effect = None
        self.assertEqual(self.process(incoming).replies_sent, 1)
        self.assertIn(remark, self.last_reply()["text"])
        self.process(self.choose("编辑备注"))
        self.process(self.message("/cancel"))
        self.assertIn("已取消", self.last_reply()["text"])
        self.assertFalse(TronSubscriptionDraft.objects.exists())
        subscription.refresh_from_db()
        self.assertEqual(subscription.remark, remark)
        self.assertEqual(self.process(incoming).replies_sent, 0)

    def test_direction_controls_require_owner_and_keep_pending_notifications(self):
        subscription = self.subscription(self.ADDRESS)
        other = self.subscription(self.ADDRESS, user_id=99)
        queued = TronNotification.objects.create(
            subscription=subscription, kind=TronNotification.Kind.TRANSFER,
            source_id=1, observed_at=timezone.now(), text="已排队的支出提醒",
        )
        self.process(self.action("addresses"))
        self.process(self.choose(self.ADDRESS))
        self.assertIn("转账方向：收入和支出", self.last_reply()["text"])
        choose_incoming = self.choose("仅提醒入账")

        self.process(self.callback(choose_incoming["callback_query"]["data"], user_id=99))
        self.assertIn("不在你的监听列表", self.last_reply()["text"])
        subscription.refresh_from_db()
        self.assertFalse(subscription.incoming_only)

        self.process(choose_incoming)
        self.assertIn("转账方向：仅入账", self.last_reply()["text"])
        subscription.refresh_from_db()
        other.refresh_from_db()
        self.assertTrue(subscription.incoming_only)
        self.assertFalse(other.incoming_only)

        self.process(self.choose("提醒收入和支出"))
        self.assertEqual(self.process(choose_incoming).replies_sent, 0)
        subscription.refresh_from_db()
        queued.refresh_from_db()
        self.assertFalse(subscription.incoming_only)
        self.assertEqual(queued.status, TronNotification.Status.PENDING)

    def test_address_controls_pause_and_confirm_delete_only_for_the_owner(self):
        subscription = self.subscription(self.ADDRESS)
        other = self.subscription(self.ADDRESS, user_id=99)

        self.process(self.action("addresses"))
        self.process(self.choose(self.ADDRESS))
        self.process(self.choose("暂停转账监听"))
        subscription.refresh_from_db()
        other.refresh_from_db()
        self.assertIsNone(subscription.transfer_started_at)
        self.assertIsNotNone(other.transfer_started_at)
        self.process(self.choose("恢复转账监听"))
        subscription.refresh_from_db()
        self.assertIsNotNone(subscription.transfer_started_at)

        self.process(self.choose("删除监听地址"))
        own_confirm = self.choose("确认删除")
        cancel = self.choose("取消")
        wrong_confirm = self.callback(own_confirm["callback_query"]["data"], user_id=99)
        self.process(wrong_confirm)
        self.assertTrue(TronSubscription.objects.filter(pk=subscription.pk).exists())
        self.assertTrue(TronSubscription.objects.filter(pk=other.pk).exists())

        self.process(cancel)
        self.process(own_confirm)
        self.assertTrue(TronSubscription.objects.filter(pk=subscription.pk).exists())

        self.process(self.action("addresses"))
        self.process(self.choose(self.ADDRESS))
        self.process(self.choose("删除监听地址"))
        confirm = self.choose("确认删除")
        self.process(confirm)
        self.assertEqual(self.process(confirm).replies_sent, 0)
        self.assertFalse(TronSubscription.objects.filter(pk=subscription.pk).exists())
        self.assertTrue(TronSubscription.objects.filter(pk=other.pk).exists())
        self.assertTrue(TronAddress.objects.filter(address=self.ADDRESS).exists())

    def test_gram_prompt_and_888_menu_do_not_start_address_input(self):
        for action, prompt, text in (
            ("gram", "gram地址监听\n请输入要监听的地址。", self.ADDRESS),
            ("price_888", "💎 +888 价格监控\n查看在售号码，或按 TON 和美元设置到价提醒。", "88800000000"),
        ):
            with self.subTest(action=action):
                self.process(self.action(action))
                self.assertEqual(self.last_reply()["text"], prompt)
                self.assertFalse(TronSubscriptionDraft.objects.exists())
                self.process(self.message(text))
                self.assertFalse(TronSubscription.objects.exists())
        self.assertFalse(TronAddress.objects.exists())
