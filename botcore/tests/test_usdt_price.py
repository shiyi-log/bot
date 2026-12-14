"""用假盘口和 Telegram 传输检查 U 价查询、筛选和重放。"""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import Mock, patch

from django.db import connection, transaction
from django.test import TransactionTestCase

from botcore.bot.button_modules import parse_button_callback
from botcore.bot.recharge_drafts import begin_recharge
from botcore.bot.transport import TelegramTransport
from botcore.bot.updates import handle_update
from botcore.commerce.models import ShopRechargeDraft
from botcore.commerce.services import ShopOwner
from botcore.models import TelegramBot, TelegramUpdateReceipt
from botcore.services.okx_c2c import Offer, PriceBook, PriceDisabled, PriceUnavailable
from botcore.tests.test_telegram_commands import message


def book(direction):
    if direction == "sell":
        offers = (Offer(Decimal("6.51"), "卖出示例", "certified", ("bank", "wxPay")),)
    else:
        offers = tuple(
            Offer(Decimal("6.62"), f"示例{i}", "diamond", ("aliPay",)) for i in range(12)
        ) + (Offer(Decimal("6.70"), "银行卡示例", "certified", ("bank",)),)
    return PriceBook(datetime(2026, 12, 13, 18, 7, 46, tzinfo=timezone.utc), offers)


def click(update_id, data, markup=None):
    return {"update_id": update_id, "callback_query": {
        "from": {"id": 42, "first_name": "小明"}, "id": f"cb-{update_id}", "data": data,
        "message": {"chat": {"id": 42, "type": "private"}, "message_id": 100, "reply_markup": markup},
    }}


class UsdtPriceTelegramTests(TransactionTestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(
            name="测试", username="demo_bot", enabled=True, telegram_id=123, welcome_enabled=False,
        )
        self.transport = Mock(spec=TelegramTransport)
        self.transport.telegram_bot_id = 123
        self.fetch = self.enterContext(patch("botcore.bot.usdt_price.get_book", side_effect=book))

    def process(self, update):
        return handle_update(update, self.transport, self.bot)

    def test_price_page_and_filter_edit_keep_amount_and_direction(self):
        self.process(message(1, "/uprice 662"))
        reply = self.transport.send_message.call_args.kwargs
        self.assertIn("欧易 全部 2026-12-14 02:07:46", reply["text"])
        self.assertIn("662 / 6.62 = 100.00", reply["text"])
        self.assertEqual(reply["text"].count("💎"), 10)
        self.assertNotIn("示例10", reply["text"])
        markup = reply["reply_markup"]
        payments, sides = markup["inline_keyboard"]
        self.assertEqual([b["text"] for b in payments], ["✅全部", "银行卡", "支付宝", "微信"])
        self.assertIn("买入", sides[0]["text"])
        self.assertEqual(len(reply["entities"]), 11)
        for field in reply["entities"][:10]:
            encoded = reply["text"].encode("utf-16-le")
            start = field["offset"] * 2
            self.assertEqual(encoded[start:start + field["length"] * 2].decode("utf-16-le"), "6.62")
        change = click(2, payments[1]["callback_data"], markup)
        self.process(change)
        self.process(change)
        self.transport.edit_message_text.assert_called_once()
        edit = self.transport.edit_message_text.call_args.kwargs
        self.assertEqual(edit["message_id"], 100)
        self.assertIn("银行卡示例", edit["text"])
        self.assertIn("662 / 6.70 = 98.81", edit["text"])
        self.assertNotIn("💎", edit["text"])
        markup = edit["reply_markup"]
        self.assertEqual(markup["inline_keyboard"][0][1]["text"], "✅银行卡")
        self.process(click(3, markup["inline_keyboard"][1][1]["callback_data"], markup))
        edit = self.transport.edit_message_text.call_args.kwargs
        self.assertIn("卖出示例", edit["text"])
        self.assertIn("662 / 6.51 = 101.69", edit["text"])
        self.assertIn("✅卖出", edit["reply_markup"]["inline_keyboard"][1][1]["text"])
        self.transport.send_message.assert_called_once()
        self.fetch.assert_called_with("sell")

    def test_configured_button_template_and_disabled_old_filter(self):
        for uid, placement in enumerate(["keyboard", "inline"], 1):
            button = self.bot.buttons.create(
                text="查价", module="usdt_price", placement=placement, callback_text="参考行情\n{content}",
            )
            trigger = message(uid, "查价") if placement == "keyboard" else click(uid, f"module:{button.pk}:usdt_price")
            self.process(trigger)
            reply = self.transport.send_message.call_args.kwargs
            self.assertTrue(reply["text"].startswith("参考行情\n"))
            self.assertIn("0 / 6.62 = 0.00", reply["text"])
            self.assertNotIn("price_request", reply)
            button.enabled = False
            button.save()
            markup = reply["reply_markup"]
            self.process(click(10 + uid, markup["inline_keyboard"][0][1]["callback_data"], markup))
            self.assertIn("失效", self.transport.send_message.call_args.kwargs["text"])
        self.assertEqual(self.fetch.call_count, 2)
        self.transport.edit_message_text.assert_not_called()

    def test_query_stays_outside_transaction_and_retries_exact_reply(self):
        def read(direction):
            self.assertFalse(connection.in_atomic_block)
            return book(direction)

        self.fetch.side_effect = read
        self.transport.send_message.side_effect = [OSError("离线"), None]
        update = message(1, "实时 U 价")
        with self.assertRaises(OSError):
            self.process(update)
        first = self.transport.send_message.call_args
        self.assertIn("示例0", first.kwargs["text"])
        self.process(update)
        self.process(update)
        self.assertEqual(self.transport.send_message.call_args, first)
        self.assertEqual(self.transport.send_message.call_count, 2)
        self.fetch.assert_called_once()
        self.assertEqual(TelegramUpdateReceipt.objects.get().pending_replies, [])

    def test_switching_to_price_button_exits_recharge_input_but_refresh_does_not(self):
        deposit = self.bot.buttons.create(text="充值", module="recharge", position=2)
        owner = ShopOwner(self.bot.pk, 123, 42)
        for uid, placement in enumerate(("inline", "keyboard"), 1):
            button = self.bot.buttons.create(text="查价", module="usdt_price", placement=placement)
            with transaction.atomic():
                begin_recharge(owner, deposit, "测试地址", "TRX")
            self.process(message(uid, "查价") if placement == "keyboard" else click(uid, f"module:{button.pk}:usdt_price"))
            self.assertFalse(ShopRechargeDraft.objects.exists())
            markup = self.transport.send_message.call_args.kwargs["reply_markup"]
            with transaction.atomic():
                begin_recharge(owner, deposit, "测试地址", "TRX")
            self.process(click(20 + uid, markup["inline_keyboard"][0][1]["callback_data"], markup))
            self.assertTrue(ShopRechargeDraft.objects.exists())

    def test_targeted_command_invalid_amount_and_error_states(self):
        self.process(message(1, "/uprice@other_bot", group=True))
        self.transport.send_message.assert_not_called()
        for i, value in enumerate(["-1", "0.123", "NaN", "1e4", "2 3", "10000000000000"], 2):
            self.process(message(i, f"/uprice {value}"))
            self.assertIn("/uprice", self.transport.send_message.call_args.kwargs["text"])
        self.fetch.assert_not_called()
        self.process(message(10, "/uprice@demo_bot 卖出 100", group=True))
        self.assertIn("卖出示例", self.transport.send_message.call_args.kwargs["text"])
        self.process(message(11, "U价 100"))
        markup = self.transport.send_message.call_args.kwargs["reply_markup"]
        self.process(click(12, markup["inline_keyboard"][0][3]["callback_data"], markup))
        self.assertIn("暂无", self.transport.edit_message_text.call_args.kwargs["text"])
        self.fetch.side_effect = PriceUnavailable("不可外显的异常")
        self.process(message(13, "/uprice"))
        failed = self.transport.send_message.call_args.kwargs
        self.assertIn("暂时", failed["text"])
        self.assertNotIn("不可外显", failed["text"])
        self.assertIn("inline_keyboard", failed["reply_markup"])

    def test_edit_timeout_replays_the_same_card_and_does_not_send_a_second_message(self):
        self.process(message(1, "/uprice 999999999999.99"))
        markup = self.transport.send_message.call_args.kwargs["reply_markup"]
        key = markup["inline_keyboard"][0][2]["callback_data"]
        self.assertLessEqual(len(key.encode()), 64)
        self.assertIsNone(parse_button_callback(click(2, key)))
        other_amount = key.rsplit(":", 1)[0] + ":100"
        self.assertIsNone(parse_button_callback(click(2, other_amount, markup)))
        update = click(2, key, markup)
        self.transport.edit_message_text.side_effect = [TimeoutError, None]
        with self.assertRaises(TimeoutError):
            self.process(update)
        first = self.transport.edit_message_text.call_args
        self.assertIn("✅支付宝", str(first.kwargs["reply_markup"]))
        self.assertEqual(self.process(update).replies_sent, 1)
        self.assertEqual(self.process(update).replies_sent, 0)
        self.assertEqual(self.transport.edit_message_text.call_args, first)
        self.assertEqual(self.fetch.call_count, 2)
        self.transport.send_message.assert_called_once()

    def test_local_call_disabled_and_configured_keyboard_precedence(self):
        self.fetch.side_effect = PriceDisabled
        standalone = message(1, "/uprice")
        del standalone["update_id"]
        self.process(standalone)
        self.assertIn("已停用", self.transport.send_message.call_args.kwargs["text"])
        self.bot.buttons.create(text="U价", url="https://example.test/", placement="keyboard")
        self.process(message(2, "U价"))
        self.assertEqual(self.transport.send_message.call_args.kwargs["text"], "https://example.test/")
        self.fetch.assert_called_once()
