"""验证后台配置的钱包和订单按钮只出现在私聊。"""

from urllib.parse import urlencode

from rest_framework.test import APITestCase

from botcore.middleware.welcome import build_reply_markup
from botcore.models import TelegramBot


class WalletButtonApiTests(APITestCase):
    def test_private_entries_can_move_between_placements_without_a_shop_button(self):
        bot = TelegramBot.objects.create(name="私聊菜单", enabled=True)
        modules = {"profile": "个人中心", "recharge": "充值", "balance": "余额明细", "orders": "我的订单"}
        for module, label in modules.items():
            with self.subTest(module=module):
                created = self.client.post("/api/bot-buttons/", {
                    "bot": bot.pk, "text": label, "module": module, "placement": "inline",
                }, format="json")
                self.assertEqual(created.status_code, 201)
                button_id = created.data["id"]
                path = f"/api/bot-buttons/{button_id}/"
                self.assertEqual(build_reply_markup(bot, private_chat=True), {
                    "inline_keyboard": [[{"text": label, "callback_data": f"module:{button_id}:{module}"}]],
                })
                self.assertIsNone(build_reply_markup(bot, private_chat=False))

                version = urlencode({"bot": bot.pk, "expected_updated_at": created.data["updated_at"]})
                moved = self.client.patch(f"{path}?{version}", {"placement": "keyboard"}, format="json")
                self.assertEqual(moved.status_code, 200)
                saved = self.client.get(path).data
                self.assertEqual((saved["module"], saved["placement"], saved["url"]), (module, "keyboard", ""))
                self.assertIsNone(build_reply_markup(bot, private_chat=True))
                self.assertEqual(self.client.delete(f"{path}?{version}").status_code, 409)
                latest = urlencode({"bot": bot.pk, "expected_updated_at": saved["updated_at"]})
                self.assertEqual(self.client.delete(f"{path}?{latest}").status_code, 204)
