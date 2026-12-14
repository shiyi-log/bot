"""使用假传输验证商城私聊、报价与充值提交。"""

from datetime import timedelta
from itertools import count
from unittest.mock import Mock
from uuid import uuid4

from django.test import TestCase
from django.utils import timezone

from botcore.bot.commerce_menu import parse_shop_callback
from botcore.bot.transport import MAX_TELEGRAM_IDENTIFIER, TelegramTransport
from botcore.bot.updates import handle_update
from botcore.commerce.models import ShopLedgerEntry, ShopOrder, ShopProduct
from botcore.commerce.quotes import ShopQuote
from botcore.commerce.recharges import ShopReceivingAddress, ShopRechargeRequest
from botcore.commerce.services import ShopOwner, credit_balance, shop_summary
from botcore.models import TelegramBot, TelegramBotButton, TelegramUser, TronAddress
from botcore.tron.addresses import hex_to_address


class CommerceMenuTests(TestCase):
    USER_ID = 42
    TELEGRAM_BOT_ID = 123

    def setUp(self):
        self.bot = TelegramBot.objects.create(name="商城测试机器人", telegram_id=self.TELEGRAM_BOT_ID, enabled=True)
        self.button = TelegramBotButton.objects.create(
            bot=self.bot, text="商城", module=TelegramBotButton.Module.SHOP,
        )
        self.product = ShopProduct.objects.create(
            bot=self.bot, name="样例商品", currency="USDT", price_sun=1_500_025, stock=5,
        )
        self.transport = Mock(spec=TelegramTransport)
        self.transport.telegram_bot_id = self.TELEGRAM_BOT_ID
        self.update_ids = count(1)

    def _chat(self, user_id, private):
        return {"id": user_id if private else -10001, "type": "private" if private else "supergroup"}

    def message(self, text, *, user_id=USER_ID, private=True):
        return {"update_id": next(self.update_ids), "message": {
            "text": text, "from": {"id": user_id}, "chat": self._chat(user_id, private),
        }}

    def callback(self, data, *, user_id=USER_ID, private=True):
        update_id = next(self.update_ids)
        return {"update_id": update_id, "callback_query": {
            "id": f"commerce-click-{update_id}", "data": data, "from": {"id": user_id},
            "message": {"chat": self._chat(user_id, private)},
        }}

    def process(self, update):
        handle_update(update, self.transport, self.bot)
        return self.transport.send_message.call_args.kwargs

    def choose(self, text, *, user_id=USER_ID, menu=None):
        rows = (menu or self.transport.send_message.call_args.kwargs)["reply_markup"]["inline_keyboard"]
        controls = {button["text"]: button["callback_data"] for row in rows for button in row}
        self.assertIn(text, controls)
        return self.callback(controls[text], user_id=user_id)

    def credit(self):
        TelegramUser.objects.get_or_create(telegram_id=self.USER_ID)
        owner = ShopOwner(self.bot.pk, self.TELEGRAM_BOT_ID, self.USER_ID)
        credit_balance(owner, currency="USDT", amount_sun=8_000_000, reference="commerce-menu-test")
        return owner

    def create_quote(self):
        self.process(self.callback(f"module:{self.button.pk}:shop"))
        self.process(self.choose("商品列表"))
        self.process(self.choose(self.product.name))
        self.process(self.choose("2 件"))
        return self.choose("确认下单")

    def test_confirm_commits_one_order_and_retries_only_reply(self):
        owner = self.credit()
        confirm = self.create_quote()
        self.assertIn("3.00005 USDT", self.transport.send_message.call_args.kwargs["text"])
        self.transport.send_message.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.process(confirm)
        order = ShopOrder.objects.get()
        self.assertEqual(order.quantity, 2)
        self.assertEqual(order.total_sun, 3_000_050)
        self.assertEqual(shop_summary(owner).usdt_balance_sun, 4_999_950)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 3)
        self.transport.send_message.side_effect = None
        self.assertIn(order.public_id.hex, self.process(confirm)["text"])
        again = self.callback(confirm["callback_query"]["data"])
        self.assertIn(order.public_id.hex, self.process(again)["text"])
        self.assertEqual(ShopOrder.objects.count(), 1)
        self.assertEqual(ShopLedgerEntry.objects.filter(order=order).count(), 1)

        detail = self.choose("查看订单")
        self.assertIn("待交付", self.process(detail)["text"])
        self.assertIn("订单不存在", self.process(self.callback(detail["callback_query"]["data"], user_id=43))["text"])
        self.transport.telegram_bot_id = 124
        self.assertIn("订单不存在", self.process(self.callback(detail["callback_query"]["data"]))["text"])

    def test_insufficient_balance_offers_recharge_without_order_or_inventory_change(self):
        address = hex_to_address("41" + "12" * 20)
        ShopReceivingAddress.objects.create(bot=self.bot, telegram_bot_id=self.TELEGRAM_BOT_ID, address=address)
        self.assertIn("余额不足", self.process(self.create_quote())["text"])
        self.assertIn("选择充值币种", self.process(self.choose("充值"))["text"])
        self.assertFalse(ShopOrder.objects.exists())
        self.assertFalse(ShopLedgerEntry.objects.exists())
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 5)

    def test_shop_confirmation_rechecks_owner_price_and_expiry(self):
        self.credit()
        confirm = self.create_quote()
        data = confirm["callback_query"]["data"]
        self.assertIn("报价已失效", self.process(self.callback(data, user_id=43))["text"])
        self.product.price_sun = 1_600_000
        self.product.save(update_fields=["price_sun"])
        self.assertIn("价格已更新", self.process(confirm)["text"])
        ShopQuote.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertIn("报价已失效", self.process(self.callback(data))["text"])
        self.assertFalse(ShopOrder.objects.exists())

    def test_shop_works_from_bottom_keyboard_and_keeps_group_actions_private(self):
        self.process(self.message("/start", private=False))
        self.assertIsNone(self.transport.send_message.call_args.kwargs["reply_markup"])
        response = self.process(self.callback(f"module:{self.button.pk}:shop", private=False))
        self.assertIn("请在机器人私聊", response["text"])

        self.button.placement = TelegramBotButton.Placement.KEYBOARD
        self.button.save(update_fields=["placement"])
        self.transport.send_message.reset_mock()
        self.process(self.message("商城"))
        # 群里的 /start 不消耗首次私聊欢迎，商品入口保留在第一条回复里。
        menu, welcome = self.transport.send_message.call_args_list
        self.assertIn("USDT 储值余额：0", menu.kwargs["text"])
        self.assertIn("欢迎", welcome.kwargs["text"])
        self.assertIn(self.product.name, self.process(self.choose("商品列表", menu=menu.kwargs))["text"])

    def test_recharge_command_and_history_use_current_private_identity(self):
        tx_id = "ab" * 32
        address = hex_to_address("41" + "12" * 20)
        TronAddress.objects.create(address=address)
        ShopReceivingAddress.objects.create(bot=self.bot, telegram_bot_id=self.TELEGRAM_BOT_ID, address=address)

        response = self.process(self.message(f"/shop_recharge {tx_id}", private=False))
        self.assertIn("请在机器人私聊", response["text"])
        self.assertFalse(ShopRechargeRequest.objects.exists())

        update = self.message(f"/shop_recharge {tx_id.upper()}")
        self.assertIn("无需提交交易哈希", self.process(update)["text"])
        self.process(update)
        self.assertFalse(ShopRechargeRequest.objects.exists())
        self.process(self.choose("USDT"))
        self.process(self.message("100"))
        order = ShopRechargeRequest.objects.get()
        self.assertEqual(order.currency, "USDT")

        self.process(self.callback(f"module:{self.button.pk}:shop"))
        history = self.choose("充值与记录")
        response = self.process(history)
        self.assertIn(order.order_number, str(response))
        self.assertIn("待到账", str(response))
        self.assertNotIn(order.order_number, str(self.process(self.callback(history["callback_query"]["data"], user_id=43))))

    def test_callback_accepts_maximum_bot_button_identifier_with_uuid(self):
        quote_id = uuid4()
        data = f"shop:{MAX_TELEGRAM_IDENTIFIER}:commit:{quote_id.hex}"
        self.assertEqual(len(data.encode("utf-8")), 64)
        self.assertEqual(parse_shop_callback(data).argument, quote_id)
        self.assertIsNone(parse_shop_callback(f"{data}f"))
