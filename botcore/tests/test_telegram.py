import json
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs
from uuid import uuid4

from django.test import TestCase
from django.utils import timezone

from botcore.bot.transport import TelegramBotAPITransport, TelegramBotIdentity, TelegramReplyRejected
from botcore.bot.updates import TelegramReplyInProgress, handle_update
from botcore.models import (
    TelegramBot,
    TelegramBotButton,
    TelegramBotUser,
    TelegramGroup,
    TelegramGroupMember,
    TelegramUpdateReceipt,
    TelegramUser,
)


class FakeTransport:
    def __init__(self):
        self.messages = []

    def send_message(self, chat_id, text, reply_markup=None):
        self.messages.append((chat_id, text, reply_markup))


@patch.dict("os.environ", ENABLE_TELEGRAM_NETWORK="1")
class TelegramBotAPITransportTests(TestCase):
    def test_get_updates_requires_ids_even_for_unrecognized_messages(self):
        transport = TelegramBotAPITransport("fake-token-for-poll-test")
        for response in (None, {}, [None], [{}], [{"update_id": True}], [{"update_id": "35"}]):
            with self.subTest(response=response), patch.object(transport, "_request", return_value=response):
                with self.assertRaisesMessage(ValueError, "Invalid Telegram update batch"):
                    transport.get_updates(offset=None, timeout=0)
        with patch.object(transport, "_request", return_value=[{"update_id": 35}]):
            self.assertEqual(transport.get_updates(offset=None, timeout=0), [{"update_id": 35}])

    def test_get_me_returns_public_bot_identity(self):
        transport = TelegramBotAPITransport("fake-token-for-identity-test")
        with patch.object(transport, "_request", return_value={
            "id": 12345678901, "is_bot": True, "first_name": "Example", "last_name": "Bot",
            "username": "example_bot", "can_join_groups": True,
        }) as request:
            self.assertEqual(transport.get_me(), TelegramBotIdentity(12345678901, "Example Bot", "example_bot"))
        request.assert_called_once_with("getMe", {})
        self.assertEqual(transport.telegram_bot_id, 12345678901)

    def test_get_me_rejects_missing_identity_or_non_bot_profile(self):
        transport = TelegramBotAPITransport("fake-token-for-invalid-profile-test")
        for response in (
            None,
            {"id": 12345678901, "is_bot": False, "first_name": "Example"},
            {"id": True, "is_bot": True, "first_name": "Example"},
            {"id": 12345678901, "is_bot": True, "first_name": " "},
        ):
            with self.subTest(response=response), patch.object(transport, "_request", return_value=response):
                with self.assertRaisesMessage(ValueError, "Invalid Telegram bot profile"):
                    transport.get_me()

    def test_get_me_uses_a_shorter_timeout_than_polling_and_replies(self):
        transport = TelegramBotAPITransport("123:synthetic-transport-token")
        responses = [
            BytesIO(b'{"ok": true, "result": {"id": 123, "is_bot": true, "first_name": "Test Bot"}}'),
            BytesIO(b'{"ok": true, "result": []}'),
            BytesIO(b'{"ok": true, "result": {}}'),
        ]
        with patch("botcore.bot.transport.urllib.request.urlopen", side_effect=responses) as open_url:
            transport.get_me()
            transport.get_updates(offset=None, timeout=30)
            transport.send_message(42, "Reply")

        self.assertEqual([request.kwargs["timeout"] for request in open_url.call_args_list], [10, 60, 60])

    def test_send_message_encodes_entities_and_keyboard_in_same_form(self):
        transport = TelegramBotAPITransport("1:synthetic-token")
        text = "🔴 支出\n<备注> & 示例"
        entities = [{"type": "bold", "offset": 0, "length": 5}]
        markup = {"inline_keyboard": [[{"text": "查看详情", "url": "https://example.com/"}]]}
        response = BytesIO(b'{"ok": true, "result": {}}')
        with patch("botcore.bot.transport.urllib.request.urlopen", return_value=response) as open_url:
            transport.send_message(42, text, markup, entities=entities)
        form = parse_qs(open_url.call_args.kwargs["data"].decode())
        self.assertEqual(form["text"], [text])
        self.assertEqual(json.loads(form["entities"][0]), entities)
        self.assertEqual(json.loads(form["reply_markup"][0]), markup)
        self.assertNotIn("parse_mode", form)
        self.assertNotIn("link_preview_options", form)

    def test_transaction_links_leave_the_message_without_a_web_preview(self):
        transport = TelegramBotAPITransport("1:synthetic-token")
        entities = [{"type": "text_link", "offset": 0, "length": 8, "url": "https://example.com/transaction"}]
        with patch.object(transport, "_request", return_value={"message_id": 52}) as request:
            transport.send_message(42, "1.00 TRX", entities=entities)
        payload = request.call_args.args[1]
        self.assertEqual(json.loads(payload["link_preview_options"]), {"is_disabled": True})
        self.assertEqual(json.loads(payload["entities"]), entities)

    def test_plain_messages_and_replies_with_id_keep_existing_fields(self):
        transport = TelegramBotAPITransport("1:synthetic-token")
        markup = {"inline_keyboard": [[{"text": "返回", "callback_data": "back"}]]}
        with patch.object(transport, "_request", return_value={"message_id": 51}) as request:
            transport.send_message(42, "旧消息")
            request.assert_called_once_with("sendMessage", {"chat_id": 42, "text": "旧消息"})
            transport.send_message(42, "空格式", entities=[])
            request.assert_called_with("sendMessage", {"chat_id": 42, "text": "空格式"})
            self.assertEqual(transport.send_message_with_id(42, "回复", markup), 51)
            request.assert_called_with("sendMessage", {
                "chat_id": 42, "text": "回复", "reply_markup": json.dumps(markup),
            })

    def test_permanent_rejection_is_distinct_from_an_uncertain_failure(self):
        transport = TelegramBotAPITransport("1:fake-token-for-send-test")
        cases = (
            (400, TelegramReplyRejected), (403, TelegramReplyRejected), (429, HTTPError), (502, HTTPError),
        )
        for status, error in cases:
            with self.subTest(status=status), patch.object(transport, "_request", side_effect=HTTPError(
                transport.base_url, status, "private detail", None, None,
            )):
                with self.assertRaises(error):
                    transport.send_message(42, "Reply")


class TelegramUpdateTests(TestCase):
    def setUp(self):
        self.transport = FakeTransport()

    def test_retry_after_send_timeout_does_not_repeat_message_counters(self):
        bot = TelegramBot.load_default()
        update = {"update_id": 71, "message": {
            "from": {"id": 42, "first_name": "Alice"},
            "chat": {"id": -42, "type": "supergroup", "title": "Team"},
            "text": "/start",
        }}
        with patch.object(self.transport, "send_message", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                handle_update(update, self.transport, bot=bot)

        restarted_transport = FakeTransport()
        self.assertEqual(handle_update(update, restarted_transport, bot=bot).replies_sent, 1)
        self.assertEqual(handle_update(update, restarted_transport, bot=bot).replies_sent, 0)
        self.assertEqual(len(restarted_transport.messages), 1)
        self.assertEqual(TelegramUser.objects.get(telegram_id=42).message_count, 1)
        self.assertEqual(TelegramBotUser.objects.get(bot=bot, user__telegram_id=42).message_count, 1)
        self.assertEqual(TelegramGroup.objects.get(telegram_id=-42).message_count, 1)
        self.assertEqual(TelegramGroupMember.objects.get(bot=bot, group__telegram_id=-42).message_count, 1)

    def test_first_private_welcome_survives_a_send_failure(self):
        update = {"update_id": 72, "message": {
            "from": {"id": 42, "first_name": "Alice"},
            "chat": {"id": 42, "type": "private"},
            "text": "hello",
        }}
        with patch.object(self.transport, "send_message", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                handle_update(update, self.transport)
        self.assertEqual(handle_update(update, self.transport).replies_sent, 1)
        self.assertEqual(handle_update(update, self.transport).replies_sent, 0)
        self.assertEqual(TelegramUser.objects.get(telegram_id=42).message_count, 1)

    def test_partial_member_welcomes_resume_at_the_unconfirmed_reply(self):
        bot = TelegramBot.objects.create(name="Greeter", welcome_message="Welcome {first_name}")
        TelegramBotButton.objects.create(bot=bot, text="Docs", url="https://example.com/old")
        update = {"update_id": 73, "message": {
            "from": {"id": 1, "first_name": "Admin"},
            "chat": {"id": -42, "type": "group", "title": "Team"},
            "text": "/chatid",
            "new_chat_members": [
                {"id": 2, "first_name": "Alice"},
                {"id": 3, "first_name": "Bob"},
                {"id": 4, "first_name": "Charlie"},
                {"id": 5, "first_name": "Other bot", "is_bot": True},
            ],
        }}

        def send(chat_id, text, reply_markup):
            self.transport.send_message(chat_id, text, reply_markup)
            if text == "Welcome Bob":
                raise TimeoutError

        interrupted = FakeTransport()
        with patch.object(interrupted, "send_message", side_effect=send):
            with self.assertRaises(TimeoutError):
                handle_update(update, interrupted, bot=bot)
        bot.welcome_message = "Updated {first_name}"
        bot.save(update_fields=["welcome_message"])
        TelegramBotButton.objects.filter(bot=bot).update(url="https://example.com/new")

        restarted = FakeTransport()
        self.assertEqual(handle_update(update, restarted, bot=bot).replies_sent, 2)
        self.assertEqual(handle_update(update, restarted, bot=bot).replies_sent, 0)
        self.assertEqual([reply[1] for reply in self.transport.messages], ["群组 ID: -42", "Welcome Alice", "Welcome Bob"])
        self.assertEqual([reply[1] for reply in restarted.messages], ["Welcome Bob", "Welcome Charlie"])
        self.assertEqual(restarted.messages[0][2], {
            "inline_keyboard": [[{"text": "Docs", "url": "https://example.com/old"}]],
        })
        self.assertEqual(dict(TelegramUser.objects.values_list("telegram_id", "message_count")), {1: 1, 2: 0, 3: 0, 4: 0})
        self.assertEqual(
            dict(TelegramBotUser.objects.filter(bot=bot).values_list("user__telegram_id", "message_count")),
            {1: 1, 2: 0, 3: 0, 4: 0},
        )
        self.assertEqual(TelegramGroup.objects.get(telegram_id=-42).message_count, 1)
        # 合成入群服务消息即使带有命令字段，也不能把邀请者计为发言成员。
        self.assertFalse(TelegramGroupMember.objects.filter(bot=bot).exists())
        receipt = TelegramUpdateReceipt.objects.get(bot=bot)
        self.assertEqual(receipt.pending_replies, [])
        self.assertIsNone(receipt.send_lease_id)

    def test_conflicting_delivery_claim_does_not_send_and_expiry_allows_recovery(self):
        bot = TelegramBot.load_default()
        update = {"update_id": 74, "message": {
            "from": {"id": 42}, "chat": {"id": 42, "type": "private"}, "text": "/id",
        }}
        with patch.object(self.transport, "send_message", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                handle_update(update, self.transport, bot=bot)

        now = timezone.now()
        TelegramUpdateReceipt.objects.filter(bot=bot).update(
            send_lease_id=uuid4(), send_lease_until=now + timedelta(minutes=1),
        )
        with self.assertRaises(TelegramReplyInProgress):
            handle_update(update, self.transport, bot=bot)
        self.assertEqual(self.transport.messages, [])

        TelegramUpdateReceipt.objects.filter(bot=bot).update(send_lease_until=now)
        self.assertEqual(handle_update(update, self.transport, bot=bot).replies_sent, 1)
        self.assertEqual(TelegramUser.objects.get(telegram_id=42).message_count, 1)

    def test_rejection_is_logged_and_acknowledged_without_repeating(self):
        update = {"update_id": 75, "message": {
            "from": {"id": 42}, "chat": {"id": 42, "type": "private"}, "text": "/id",
        }}
        with patch.object(self.transport, "send_message", side_effect=TelegramReplyRejected(403)) as send:
            with self.assertLogs("botcore.services.telegram", level="ERROR") as logs:
                self.assertEqual(handle_update(update, self.transport).replies_sent, 0)
            self.assertIn("http_status=403", logs.output[0])
            self.assertEqual(handle_update(update, self.transport).replies_sent, 0)
        send.assert_called_once()

    def test_receipt_and_counters_roll_back_together_before_sending(self):
        update = {"update_id": 76, "message": {
            "from": {"id": 42}, "chat": {"id": -42, "type": "group"}, "text": "/start",
        }}
        with patch("botcore.middleware.welcome.build_reply_markup", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                handle_update(update, self.transport)
        self.assertFalse(TelegramUpdateReceipt.objects.exists())
        self.assertFalse(TelegramUser.objects.exists())
        self.assertFalse(TelegramGroup.objects.exists())
        self.assertFalse(TelegramGroupMember.objects.exists())
        self.assertEqual(self.transport.messages, [])
        self.assertEqual(handle_update(update, self.transport).replies_sent, 1)

    def test_shared_update_id_deduplicates_only_within_same_bot_and_stream(self):
        bot = TelegramBot.load_default()
        other = TelegramBot.objects.create(name="Second bot")
        update = {"update_id": 77, "message": {
            "from": {"id": 42}, "chat": {"id": 42, "type": "private"}, "text": "/id",
        }}
        with patch.object(TelegramBotAPITransport, "send_message") as send:
            for config, token, expected_replies in (
                (bot, "17:fake-first-token", 1),
                (bot, "17:fake-rotated-token", 0),
                (bot, "18:fake-other-identity-token", 1),
                (other, "17:fake-first-token", 1),
            ):
                with self.subTest(config=config.pk, expected_replies=expected_replies):
                    transport = TelegramBotAPITransport(token)
                    result = handle_update(update, transport, bot=config)
                    self.assertEqual(result.replies_sent, expected_replies)
        self.assertEqual(send.call_count, 3)
        self.assertEqual(TelegramUser.objects.get(telegram_id=42).message_count, 3)
        self.assertEqual(TelegramBotUser.objects.get(bot=bot).message_count, 2)
        self.assertEqual(TelegramBotUser.objects.get(bot=other).message_count, 1)

    def test_expired_receipts_do_not_block_ids_reused_after_an_idle_period(self):
        bot = TelegramBot.load_default()
        old_receipt = TelegramUpdateReceipt.objects.create(bot=bot, update_id=71)
        recent_receipt = TelegramUpdateReceipt.objects.create(bot=bot, update_id=72)
        TelegramUpdateReceipt.objects.filter(pk=old_receipt.pk).update(created_at=timezone.now() - timedelta(days=7))
        message = {"from": {"id": 42}, "chat": {"id": 42, "type": "private"}, "text": "/id"}

        self.assertEqual(handle_update({"update_id": 71, "message": message}, self.transport, bot=bot).replies_sent, 1)
        self.assertEqual(handle_update({"update_id": 72, "message": message}, self.transport, bot=bot).replies_sent, 0)
        self.assertFalse(TelegramUpdateReceipt.objects.filter(pk=old_receipt.pk).exists())
        self.assertTrue(TelegramUpdateReceipt.objects.filter(pk=recent_receipt.pk).exists())
        self.assertEqual(TelegramUser.objects.get(telegram_id=42).message_count, 1)

    def test_first_private_interaction_persists_user_and_welcomes(self):
        result = handle_update({"message": {
            "from": {"id": 42, "first_name": "Alice", "username": "alice", "is_bot": False},
            "chat": {"id": 42, "type": "private"},
            "text": "hello",
        }}, self.transport)
        self.assertEqual(result.user_id, 42)
        self.assertTrue(TelegramUser.objects.filter(telegram_id=42).exists())
        self.assertEqual(len(self.transport.messages), 1)
        self.assertIn("Alice", self.transport.messages[0][1])

        handle_update({"message": {
            "from": {"id": 42, "first_name": "Alice", "is_bot": False},
            "chat": {"id": 42, "type": "private"},
            "text": "again",
        }}, self.transport)
        self.assertEqual(len(self.transport.messages), 1)

    def test_id_and_chatid_commands(self):
        base = {
            "from": {"id": 99, "first_name": "User", "is_bot": False},
            "chat": {"id": -100123, "type": "supergroup", "title": "Ops"},
        }
        handle_update({"message": {**base, "text": "/id@sample_bot"}}, self.transport)
        handle_update({"message": {**base, "text": "/chatid"}}, self.transport)
        self.assertEqual(self.transport.messages, [
            (-100123, "用户 ID: 99", None),
            (-100123, "群组 ID: -100123", None),
        ])
        self.assertTrue(TelegramGroup.objects.filter(telegram_id=-100123).exists())

    def test_new_member_welcome_uses_configured_template(self):
        bot = TelegramBot.load_default()
        bot.welcome_message = "Hi {first_name}, welcome to {group_title}"
        bot.save()
        handle_update({"message": {
            "from": {"id": 1, "first_name": "Admin", "is_bot": False},
            "chat": {"id": -7, "type": "group", "title": "Team"},
            "new_chat_members": [{"id": 2, "first_name": "Bob", "is_bot": False}],
        }}, self.transport)
        self.assertIn((-7, "Hi Bob, welcome to Team", None), self.transport.messages)
        self.assertTrue(TelegramUser.objects.filter(telegram_id=2).exists())
        self.assertFalse(TelegramGroupMember.objects.exists())

    def test_group_member_is_collected_only_after_speaking(self):
        handle_update({"message": {
            "from": {"id": 21, "first_name": "Alice", "username": "old_name", "is_bot": False},
            "chat": {"id": -10021, "type": "supergroup", "title": "Team"},
            "text": "hello",
        }}, self.transport)
        member = TelegramGroupMember.objects.get(group__telegram_id=-10021, user__telegram_id=21)
        self.assertEqual(member.username, "old_name")
        self.assertEqual(member.message_count, 1)

        handle_update({"message": {
            "from": {"id": 21, "first_name": "Alice", "username": "new_name", "is_bot": False},
            "chat": {"id": -10021, "type": "supergroup", "title": "Team"},
            "photo": [{"file_id": "photo-1"}],
        }}, self.transport)
        member.refresh_from_db()
        self.assertEqual(member.username, "new_name")
        self.assertEqual(member.message_count, 2)
        self.assertEqual(TelegramUser.objects.get(telegram_id=21).username, "new_name")

    def test_private_and_anonymous_messages_do_not_create_group_members(self):
        handle_update({"message": {
            "from": {"id": 30, "first_name": "Private", "is_bot": False},
            "chat": {"id": 30, "type": "private"},
            "text": "hello",
        }}, self.transport)
        handle_update({"message": {
            "from": {"id": 31, "first_name": "Admin", "is_bot": False},
            "sender_chat": {"id": -10031, "type": "supergroup", "title": "Anonymous"},
            "chat": {"id": -10031, "type": "supergroup", "title": "Anonymous"},
            "text": "anonymous message",
        }}, self.transport)
        self.assertFalse(TelegramGroupMember.objects.exists())

    def test_start_command_sends_welcome_message(self):
        handle_update({"message": {
            "from": {"id": 7, "first_name": "Starter", "is_bot": False},
            "chat": {"id": 7, "type": "private"},
            "text": "/start",
        }}, self.transport)
        self.assertEqual(len(self.transport.messages), 1)
        self.assertIn("Starter", self.transport.messages[0][1])

    def test_first_private_interaction_is_independent_for_each_bot(self):
        first_bot = TelegramBot.load_default()
        second_bot = TelegramBot.objects.create(name="Second", token_env_var="SECOND_BOT_TOKEN")
        update = {"message": {
            "from": {"id": 55, "first_name": "Multi", "is_bot": False},
            "chat": {"id": 55, "type": "private"},
            "text": "hello",
        }}

        handle_update(update, self.transport, bot=first_bot)
        handle_update(update, self.transport, bot=second_bot)

        self.assertEqual(len(self.transport.messages), 2)
        self.assertEqual(TelegramBotUser.objects.filter(user__telegram_id=55).count(), 2)

    def test_group_member_is_scoped_to_bot(self):
        first_bot = TelegramBot.load_default()
        second_bot = TelegramBot.objects.create(name="Second", token_env_var="SECOND_BOT_TOKEN")
        update = {"message": {
            "from": {"id": 77, "first_name": "Speaker", "is_bot": False},
            "chat": {"id": -77, "type": "group", "title": "Group"},
            "text": "hello",
        }}

        handle_update(update, self.transport, bot=first_bot)
        handle_update(update, self.transport, bot=second_bot)

        self.assertEqual(TelegramGroupMember.objects.filter(user__telegram_id=77).count(), 2)

    def test_start_includes_enabled_url_buttons(self):
        bot = TelegramBot.load_default()
        TelegramBotButton.objects.create(
            bot=bot, text="Docs", url="https://example.com/docs", row=1, position=1,
        )
        TelegramBotButton.objects.create(
            bot=bot, text="Support", url="https://example.com/support", row=2, position=1,
        )
        TelegramBotButton.objects.create(
            bot=bot, text="Hidden", url="https://example.com/hidden", row=2, position=2, enabled=False,
        )

        handle_update({"message": {
            "from": {"id": 88, "first_name": "Starter", "is_bot": False},
            "chat": {"id": 88, "type": "private"},
            "text": "/start",
        }}, self.transport, bot=bot)

        self.assertEqual(self.transport.messages[0][2], {
            "inline_keyboard": [
                [{"text": "Docs", "url": "https://example.com/docs"}],
                [{"text": "Support", "url": "https://example.com/support"}],
            ],
        })
