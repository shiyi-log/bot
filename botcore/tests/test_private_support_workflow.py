from unittest.mock import Mock, call, patch

from django.test import TestCase

from botcore.bot.private_support_delivery import PrivateSupportDelivery
from botcore.bot.transport import TelegramBotAPITransport, TelegramBotIdentity
from botcore.bot.updates import handle_update
from botcore.models import BotSupportSettings, PrivateSupportTask, SupportReplyLink, TelegramBot


class PrivateSupportWorkflowTests(TestCase):
    def test_polling_update_and_worker_connect_media_reply_and_address_lookup(self):
        bot = TelegramBot.objects.create(
            name="客服流程测试", enabled=True, telegram_id=901, token_env_var="PRIVATE_SUPPORT_WORKFLOW_TOKEN",
        )
        BotSupportSettings.objects.create(bot=bot, telegram_bot_id=901, admin_chat_ids=["43"])
        transport = Mock(spec=TelegramBotAPITransport)
        transport.telegram_bot_id = 901
        transport.get_me.return_value = TelegramBotIdentity(901, "客服流程测试", None)
        transport.send_message_with_id.return_value = 300
        transport.copy_message.side_effect = [301, 302]
        lookup = Mock(return_value={"text": "链上查询结果", "reply_markup": None})
        delivery = PrivateSupportDelivery(lambda token: transport, lookup)
        user = {"id": 42, "is_bot": False, "first_name": "测试用户"}
        admin = {"id": 43, "is_bot": False}
        user_chat = {"id": 42, "type": "private"}
        admin_chat = {"id": 43, "type": "private"}
        inbound = {
            "update_id": 1,
            "message": {"from": user, "chat": user_chat, "message_id": 10, "photo": [{"file_id": "fake-photo"}]},
        }
        address = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"

        with patch.dict("os.environ", {"PRIVATE_SUPPORT_WORKFLOW_TOKEN": "901:synthetic-support-token"}):
            handle_update(inbound, transport, bot)
            handle_update(inbound, transport, bot)
            self.assertEqual(delivery.deliver_batch(lookup_lane=False, stopping=lambda: False)["sent"], 1)
            self.assertEqual(set(SupportReplyLink.objects.values_list("admin_message_id", flat=True)), {300, 301})

            handle_update({
                "update_id": 2,
                "message": {
                    "from": admin, "chat": admin_chat, "message_id": 11, "reply_to_message": {"message_id": 301},
                    "voice": {"file_id": "fake-voice"},
                },
            }, transport, bot)
            self.assertEqual(delivery.deliver_batch(lookup_lane=False, stopping=lambda: False)["sent"], 2)
            self.assertEqual(transport.copy_message.call_args_list, [
                call(43, 42, 10, reply_to_message_id=300),
                call(42, 43, 11, reply_to_message_id=10),
            ])

            handle_update({
                "update_id": 3,
                "message": {"from": user, "chat": user_chat, "message_id": 12, "text": address},
            }, transport, bot)
            self.assertEqual(delivery.deliver_batch(lookup_lane=True, stopping=lambda: False)["sent"], 1)

        lookup.assert_called_once_with(address)
        transport.send_message.assert_any_call(42, "链上查询结果", None)
        self.assertEqual(PrivateSupportTask.objects.filter(kind=PrivateSupportTask.Kind.FORWARD).count(), 1)
        self.assertEqual(transport.copy_message.call_count, 2)
