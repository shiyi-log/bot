"""使用假传输验证 Telegram 个人中心按钮及订阅归属。"""

from unittest.mock import Mock
from uuid import uuid4

from django.test import TestCase
from django.utils import timezone

from botcore.bot.transport import TelegramTransport
from botcore.bot.updates import handle_update
from botcore.commerce.models import ShopProduct
from botcore.commerce.services import ShopOwner, credit_balance, place_order
from botcore.models import TelegramBot, TelegramBotButton, TelegramUser, TronAddress, TronSubscription
from botcore.tron.addresses import hex_to_address


class TelegramProfileTests(TestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(
            name="本地名称", telegram_name="测试机器人", username="test_bot", telegram_id=123, enabled=True,
        )
        self.transport = Mock(spec=TelegramTransport)
        self.transport.telegram_bot_id = 123
        self.sender = {"id": 9007199254740993, "username": "test_user", "first_name": "测试用户"}
        self.private_chat = {"id": self.sender["id"], "type": "private"}
        self.group_chat = {"id": -10042, "type": "supergroup"}

    def message(self, update_id, text, *, chat=None):
        return {"update_id": update_id, "message": {
            "from": self.sender, "chat": self.private_chat if chat is None else chat, "text": text,
        }}

    def click(self, update_id, data, *, chat=None):
        return {"update_id": update_id, "callback_query": {
            "id": f"profile-click-{update_id}", "data": data, "from": self.sender,
            "message": {"chat": self.private_chat if chat is None else chat},
        }}

    def create_subscription(self, address_suffix, *, bot=None, telegram_bot_id=123, user_id=None, active=True):
        user, _ = TelegramUser.objects.get_or_create(telegram_id=self.sender["id"] if user_id is None else user_id)
        address, _ = TronAddress.objects.get_or_create(address=hex_to_address(f"41{address_suffix * 20}"))
        TronSubscription.objects.create(
            bot=self.bot if bot is None else bot, telegram_bot_id=telegram_bot_id, user=user, address=address,
            transfer_started_at=timezone.now() if active else None,
        )

    def test_inline_profile_uses_only_clicking_user_and_current_bot_stream_and_retries_as_a_saved_reply(self):
        profile = TelegramBotButton.objects.create(
            bot=self.bot, text="个人中心", module=TelegramBotButton.Module.PROFILE,
        )
        other_bot = TelegramBot.objects.create(name="另一机器人", enabled=True)
        self.create_subscription("11")
        self.create_subscription("22", active=False)
        self.create_subscription("11", user_id=42)
        self.create_subscription("11", telegram_bot_id=456)
        self.create_subscription("11", bot=other_bot)
        owner = ShopOwner(self.bot.pk, 123, self.sender["id"])
        credit_balance(owner, currency="TRX", amount_sun=2_000_001, reference="profile-test-trx-credit")
        credit_balance(owner, currency="USDT", amount_sun=5_500_025, reference="profile-test-usdt-credit")
        credit_balance(
            ShopOwner(self.bot.pk, 456, self.sender["id"]),
            currency="USDT", amount_sun=9_000_000, reference="profile-test-other-stream-credit",
        )
        product = ShopProduct.objects.create(bot=self.bot, name="测试商品", currency="USDT", price_sun=500_000)
        place_order(
            owner, product_id=product.pk, quantity=1, expected_product_name=product.name,
            expected_currency="USDT", expected_price_sun=500_000,
            request_id=uuid4(),
        )
        handle_update(self.message(1, "/start"), self.transport, self.bot)
        entry = self.transport.send_message.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]
        self.assertEqual(entry["text"], "个人中心")

        click = self.click(2, entry["callback_data"])
        self.transport.send_message.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            handle_update(click, self.transport, self.bot)

        reply = self.transport.send_message.call_args.kwargs
        self.assertEqual(reply["chat_id"], self.sender["id"])
        self.assertEqual(
            reply["text"],
            "个人中心\n用户 ID：9007199254740993\n用户名：@test_user\n"
            "当前机器人：测试机器人（@test_bot）\nTelegram 机器人 ID：123\n已保存的监听地址：2\n"
            "商城 TRX 余额：2.000001\n商城 USDT 余额：5.000025\n商城订单数：1",
        )
        primary, secondary = reply["reply_markup"]["inline_keyboard"]
        self.assertEqual(primary, [
            {"text": "我的钱包", "callback_data": f"w:p:{profile.pk}:home"},
            {"text": "充值", "callback_data": f"w:p:{profile.pk}:deposit"},
        ])
        self.assertEqual([button["text"] for button in secondary], ["余额明细", "我的订单"])
        for button in secondary:
            self.assertTrue(0 < len(button["callback_data"].encode()) <= 64)

        self.create_subscription("33")
        self.transport.send_message.side_effect = None
        self.assertEqual(handle_update(click, self.transport, self.bot).replies_sent, 1)
        self.assertEqual(self.transport.send_message.call_args.kwargs, reply)
        self.assertEqual(handle_update(click, self.transport, self.bot).replies_sent, 0)
        self.assertEqual(self.transport.send_message.call_count, 3)
        self.transport.answer_callback_query.assert_called_with("profile-click-2")

    def test_keyboard_falls_back_to_current_local_bot_without_showing_old_identity_or_count(self):
        TelegramBotButton.objects.create(
            bot=self.bot, text="个人中心", module=TelegramBotButton.Module.PROFILE,
            placement=TelegramBotButton.Placement.KEYBOARD,
        )
        self.sender.pop("username")
        self.create_subscription("11")
        previous_owner = ShopOwner(self.bot.pk, 123, self.sender["id"])
        credit_balance(previous_owner, currency="TRX", amount_sun=1_000_000, reference="profile-test-previous-credit")
        self.transport.telegram_bot_id = 0
        handle_update(self.message(1, "/start"), self.transport, self.bot)
        self.assertEqual(
            self.transport.send_message.call_args.kwargs["reply_markup"]["keyboard"], [[{"text": "个人中心"}]],
        )

        handle_update(self.message(2, "个人中心"), self.transport, self.bot)
        self.assertIsNone(self.transport.send_message.call_args.kwargs["reply_markup"])
        self.assertEqual(
            self.transport.send_message.call_args.kwargs["text"],
            "个人中心\n用户 ID：9007199254740993\n用户名：未设置\n当前机器人：本地名称\n"
            "Telegram 机器人 ID：暂未获取\n已保存的监听地址：暂不可用\n"
            "商城 TRX 余额：暂不可用\n商城 USDT 余额：暂不可用\n商城订单数：暂不可用",
        )

        self.transport.telegram_bot_id = 456
        handle_update(self.message(3, "个人中心"), self.transport, self.bot)
        self.assertIn(
            "当前机器人：本地名称\nTelegram 机器人 ID：456\n已保存的监听地址：0\n"
            "商城 TRX 余额：0\n商城 USDT 余额：0\n商城订单数：0",
            self.transport.send_message.call_args.kwargs["text"],
        )
        wallet = self.transport.send_message.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]
        handle_update(self.click(4, wallet["callback_data"]), self.transport, self.bot)
        self.assertIn("待到账：0 笔", self.transport.send_message.call_args.kwargs["text"])

    def test_group_welcome_hides_profile_and_rejects_its_callback(self):
        profile = TelegramBotButton.objects.create(
            bot=self.bot, text="个人中心", module=TelegramBotButton.Module.PROFILE,
        )
        link = TelegramBotButton.objects.create(bot=self.bot, text="帮助", url="https://example.com", position=2)
        handle_update(self.message(1, "/start", chat=self.group_chat), self.transport, self.bot)
        self.assertEqual(self.transport.send_message.call_args.kwargs["reply_markup"], {
            "inline_keyboard": [[{"text": link.text, "url": link.url}]],
        })

        data = f"module:{profile.pk}:profile"
        handle_update(self.click(2, data, chat=self.group_chat), self.transport, self.bot)
        self.transport.send_message.assert_called_with(
            chat_id=self.group_chat["id"], text="请在机器人私聊中使用此功能。", reply_markup=None,
        )
        unrelated_bot = TelegramBot.objects.create(name="另一个机器人", enabled=True)
        handle_update(self.click(3, data), self.transport, unrelated_bot)
        self.assertIn("按钮已失效", self.transport.send_message.call_args.kwargs["text"])
