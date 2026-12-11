from functools import partial
from io import StringIO
from typing import Any
from unittest.mock import Mock

from django.test import SimpleTestCase

from botcore.bot.transport import TelegramTransport
from botcore.bot.updates import UpdateResult
from botcore.middleware.update import TelegramUpdateHandler, build_update_pipeline, compose_update_handler
from botcore.models import TelegramBot
from botcore.runtime_logging import write_runtime_event


class TelegramUpdateMiddlewareTests(SimpleTestCase):
    def test_text_log_redacts_credential_patterns_and_keeps_the_event_on_one_line(self):
        stdout = StringIO()
        handler = build_update_pipeline(
            Mock(return_value=UpdateResult(user_id=7123)), emit=partial(write_runtime_event, stdout, "telegram"),
        )
        bot_token = "123456:fake-bot-credential-for-logs"
        api_key = "fake-tron-key-in-text"
        password = "synthetic password with spaces"
        private_key = "0a" * 32
        api_key_uuid = "00000000-0000-4000-8000-000000000000"
        redis_password = "synthetic-redis-password"
        session_id = "synthetic-session-value"
        update = {"message": {
            "from": {"id": 7123}, "chat": {"id": 7123, "type": "private"},
            "text": (
                f"普通内容\n第二行\u2028控制符\x1b。\n{bot_token}\n"
                f'API_KEY={api_key}\npassword: "{password}"\n{private_key}\n{api_key_uuid}\n'
                f"redis://:{redis_password}@localhost:6379/0\nCookie: sessionid={session_id}"
            ),
        }}

        handler(update, Mock(spec=TelegramTransport), bot=TelegramBot(id=3))

        line, = stdout.getvalue().splitlines()
        self.assertIn(r'｜正文 "普通内容\n第二行\u2028控制符\u001b。', line)
        self.assertIn("API_KEY=[已隐藏]", line)
        self.assertIn("password: [已隐藏]", line)
        self.assertIn("redis://[已隐藏]@localhost:6379/0", line)
        self.assertIn("sessionid=[已隐藏]", line)
        self.assertEqual(line.count("[已隐藏]"), 7)
        for value in (bot_token, api_key, password, private_key, api_key_uuid, redis_password, session_id):
            self.assertNotIn(value, line)

    def test_protected_text_is_described_without_a_body(self):
        emit = Mock()
        handler = build_update_pipeline(Mock(return_value=UpdateResult(user_id=7123)), emit=emit)
        transport = Mock(spec=TelegramTransport)
        bot = TelegramBot(id=3)
        chat = {"id": 7123, "type": "private"}
        for protected in ({"has_protected_content": True}, {"chat": {**chat, "has_protected_content": True}}):
            with self.subTest(protected=protected):
                update = {"message": {"from": {"id": 7123}, "chat": chat, "text": "受保护的文本", **protected}}
                handler(update, transport, bot=bot)
                summary = emit.call_args.args[2]
                self.assertIn("文字消息", summary)
                self.assertNotIn("正文", summary)
                self.assertNotIn("受保护的文本", summary)

    def test_sender_chat_logs_public_name_without_the_anonymous_user_or_message_contents(self):
        stdout = StringIO()
        result = UpdateResult(user_id=7123)
        handler = build_update_pipeline(Mock(return_value=result), emit=partial(write_runtime_event, stdout, "telegram"))
        token_like = "123456:fake-bot-credential-for-logs"
        address = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"
        update = {"message": {
            "from": {"id": 7123, "first_name": "匿名占位用户"},
            "sender_chat": {"id": -889000, "title": f"示例\n频道 {token_like}"},
            "chat": {"id": -100000, "type": "supergroup"},
            "text": address,
        }}

        self.assertIs(handler(update, Mock(spec=TelegramTransport), bot=TelegramBot(id=3)), result)

        line, = stdout.getvalue().splitlines()
        self.assertIn("超级群组｜发送者 「示例 频道 [已隐藏]」｜TRON 地址消息｜本次未发送回复", line)
        for value in (token_like, address, "7123", "-889000", "-100000", "匿名占位用户"):
            self.assertNotIn(value, line)

    def test_middlewares_wrap_the_handler_in_registration_order(self):
        calls = []
        result = UpdateResult(replies_sent=2)
        update = {"update_id": 7}
        transport = Mock(spec=TelegramTransport)
        bot = TelegramBot(id=3)

        def record_handler(*args, **kwargs):
            calls.append("handler")
            return result

        terminal = Mock(side_effect=record_handler)

        def record_order(
            next_handler: TelegramUpdateHandler,
            current_update: dict[str, Any],
            current_transport: TelegramTransport,
            *,
            bot: TelegramBot,
            name: str,
        ) -> UpdateResult:
            calls.append(f"{name}:enter")
            outcome = next_handler(current_update, current_transport, bot=bot)
            calls.append(f"{name}:exit")
            return outcome

        handler = compose_update_handler(
            terminal,
            (partial(record_order, name="outer"), partial(record_order, name="inner")),
        )

        self.assertIs(handler(update, transport, bot=bot), result)
        terminal.assert_called_once_with(update, transport, bot=bot)
        self.assertEqual(calls, ["outer:enter", "inner:enter", "handler", "inner:exit", "outer:exit"])

    def test_processing_failure_propagates_without_a_success_event(self):
        failure = TimeoutError("synthetic send timeout")
        terminal = Mock(side_effect=failure)
        emit = Mock()
        handler = build_update_pipeline(terminal, emit=emit)
        update = {"update_id": 8}
        transport = Mock(spec=TelegramTransport)
        bot = TelegramBot(id=3)

        with self.assertRaises(TimeoutError) as raised:
            handler(update, transport, bot=bot)

        self.assertIs(raised.exception, failure)
        terminal.assert_called_once_with(update, transport, bot=bot)
        emit.assert_not_called()
