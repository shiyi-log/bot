"""用假 Telegram 传输验证私聊订单查询和交付状态刷新。"""

from itertools import count
from unittest.mock import Mock
from uuid import uuid4

from django.test import TestCase

from botcore.bot.order_menu import order_key, parse_order_callback
from botcore.bot.transport import MAX_TELEGRAM_IDENTIFIER, TelegramTransport
from botcore.bot.updates import handle_update
from botcore.commerce.models import ShopLedgerEntry, ShopProduct
from botcore.commerce.services import ShopOwner, credit_balance, mark_order_delivered, place_order, shop_summary
from botcore.models import TelegramBot, TelegramBotButton, TelegramUser


class OrderMenuTests(TestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="订单测试", telegram_id=123, enabled=True)
        self.button = TelegramBotButton.objects.create(
            bot=self.bot, text="我的订单", module=TelegramBotButton.Module.ORDERS,
        )
        self.transport = Mock(spec=TelegramTransport, telegram_bot_id=123)
        self.ids = count(1)
        TelegramUser.objects.create(telegram_id=42)
        self.owner = ShopOwner(self.bot.pk, 123, 42)
        credit_balance(self.owner, currency="TRX", amount_sun=20_000_000, reference="private-test-credit")
        self.product = ShopProduct.objects.create(
            bot=self.bot, name="样例商品", currency="TRX", price_sun=1_000_001, stock=20,
        )

    def place(self):
        return place_order(
            self.owner, product_id=self.product.pk, quantity=2, expected_product_name=self.product.name,
            expected_currency="TRX", expected_price_sun=self.product.price_sun, request_id=uuid4(),
        )

    def click(self, data, *, user=42, group=False, bot=None):
        sequence = next(self.ids)
        chat = {"type": "supergroup", "id": -123} if group else {"type": "private", "id": user}
        update = {"update_id": sequence, "callback_query": {
            "id": f"order-{sequence}", "from": {"id": user}, "data": data, "message": {"chat": chat},
        }}
        self.assertEqual(handle_update(update, self.transport, bot or self.bot).replies_sent, 1)
        return self.transport.send_message.call_args.kwargs

    def controls(self, reply):
        return {
            key["text"]: key["callback_data"]
            for row in reply["reply_markup"]["inline_keyboard"] for key in row if "callback_data" in key
        }

    def test_oldest_order_returns_to_its_page_and_refreshes_delivery_without_debiting_again(self):
        order = self.place()
        for _ in range(6):
            self.place()
        self.product.name = "已更名"
        self.product.save(update_fields=["name"])
        page = self.click(f"module:{self.button.pk}:orders")
        self.assertEqual(page["text"].count("2.000002 TRX · 储值余额 · 待交付"), 6)
        last = self.click(self.controls(page)["下一页"])
        self.assertEqual(last["text"].count("2.000002 TRX · 储值余额 · 待交付"), 1)
        self.assertNotIn("下一页", self.controls(last))
        target = next(data for data in self.controls(last).values() if order.public_id.hex in data)
        pending = self.click(target)
        for value in ("样例商品", "1.000001 TRX", "2.000002 TRX", "待交付", "下单时间", order.public_id.hex):
            self.assertIn(value, pending["text"])
        entity, = pending["entities"]
        self.assertEqual(entity["type"], "code")
        self.assertEqual(pending["text"][entity["offset"]:entity["offset"] + entity["length"]], order.public_id.hex)
        self.assertNotIn("交付时间", pending["text"])
        self.assertNotIn(order.request_id.hex, str(pending))
        self.assertEqual(self.click(self.controls(pending)["返回订单列表"]), last)
        mark_order_delivered(bot_id=self.bot.pk, public_id=order.public_id)
        delivered = self.click(self.controls(pending)["刷新状态"])
        self.assertIn("已交付", delivered["text"])
        self.assertIn("交付时间", delivered["text"])
        last = self.click(self.controls(delivered)["返回订单列表"])
        self.assertIn("已交付", last["text"])
        self.assertEqual(self.click(self.controls(last)["上一页"]), page)
        self.assertEqual(shop_summary(self.owner).trx_balance_sun, 5_999_986)
        self.assertEqual(ShopLedgerEntry.objects.filter(kind="order").count(), 7)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 6)

    def test_profile_shop_and_keyboard_share_orders_and_preserve_legacy_links(self):
        order = self.place()
        for position, module, back in ((2, "profile", "返回个人中心"), (3, "shop", "返回商城")):
            button = TelegramBotButton.objects.create(bot=self.bot, text=module, module=module, position=position)
            menu = self.click(f"module:{button.pk}:{module}")
            listing = self.click(self.controls(menu)["我的订单"])
            self.assertIn("样例商品", listing["text"])
            self.assertEqual(self.click(self.controls(listing)[back]), menu)
        self.assertEqual(self.click(f"shop:{button.pk}:orders:1"), listing)
        detail = self.click(f"shop:{button.pk}:detail:{order.public_id.hex}")
        self.assertIn(order.public_id.hex, detail["text"])
        self.button.placement = TelegramBotButton.Placement.KEYBOARD
        self.button.save(update_fields=["placement"])
        update = {"update_id": next(self.ids), "message": {
            "from": {"id": 42}, "chat": {"type": "private", "id": 42}, "text": self.button.text,
        }}
        self.transport.send_message.reset_mock()
        handle_update(update, self.transport, self.bot)
        self.assertIn("样例商品", self.transport.send_message.call_args_list[0].kwargs["text"])

    def test_private_account_scope_is_rechecked_for_detail_and_list(self):
        order = self.place()
        listing = order_key(self.button)["callback_data"]
        detail = order_key(self.button, "订单详情", 1, order.public_id)["callback_data"]
        self.assertIn("请在机器人私聊", self.click(detail, group=True)["text"])
        self.assertIn("按钮已失效", self.click(detail.replace("o:o:", "o:p:"))["text"])
        other = TelegramBot.objects.create(name="其他机器人", enabled=True)
        other_button = TelegramBotButton.objects.create(bot=other, text="订单", module="orders")
        for bot, button, bot_id, user in (
            (self.bot, self.button, 123, 43), (self.bot, self.button, 124, 42), (other, other_button, 123, 42),
        ):
            with self.subTest(local=bot.pk, identity=bot_id, user=user):
                self.transport.telegram_bot_id = bot_id
                key = order_key(button, "订单详情", 1, order.public_id)
                reply = self.click(key["callback_data"], user=user, bot=bot)
                self.assertIn("订单不存在", reply["text"])
                self.assertNotIn(order.public_id.hex, str(reply))
                empty = self.click(order_key(button)["callback_data"], user=user, bot=bot)
                self.assertIn("暂无订单", empty["text"])
        self.assertIn("按钮已失效", self.click(listing, bot=other)["text"])

    def test_callback_retains_full_identifiers_and_rejects_invalid_pages(self):
        button = TelegramBotButton(pk=MAX_TELEGRAM_IDENTIFIER, module="profile")
        order_id = uuid4()
        data = order_key(button, "详情", 9999, order_id)["callback_data"]
        self.assertLessEqual(len(data.encode()), 64)
        result = parse_order_callback(data)
        self.assertEqual(
            (result.button_id, result.module, result.page, result.public_id), (button.pk, "profile", 9999, order_id),
        )
        for value in ("o:o:1:back", "o:s:1:0", "o:p:1:10000", f"o:p:1:back:{order_id.hex}", f"{data}0"):
            self.assertIsNone(parse_order_callback(value))
