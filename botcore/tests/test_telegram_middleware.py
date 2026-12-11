from functools import partial
from io import StringIO
from typing import Any
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from botcore.bot.transport import TelegramTransport
from botcore.bot.updates import UpdateResult
from botcore.middleware.update import TelegramUpdateHandler, build_update_pipeline, compose_update_handler
from botcore.models import TelegramBot
from botcore.runtime_logging import write_runtime_event


class TelegramUpdateMiddlewareTests(SimpleTestCase):
    @patch("botcore.middleware.update.parse_button_callback", side_effect=ValueError("synthetic callback details"))
    def test_callback_description_error_preserves_successful_update(self, parse_button_callback):
        result = UpdateResult(user_id=7123, replies_sent=1)
        terminal = Mock(return_value=result)
        emit = Mock()
        handler = build_update_pipeline(terminal, emit=emit)
        update = {"callback_query": {
            "from": {"id": 7123}, "message": {"chat": {"id": 7123, "type": "private"}},
        }}
        transport = Mock(spec=TelegramTransport)
        bot = TelegramBot(id=3)

        self.assertIs(handler(update, transport, bot=bot), result)

        terminal.assert_called_once_with(update, transport, bot=bot)
        parse_button_callback.assert_called_once_with(update)
        emit.assert_called_once()
        self.assertIn("点击按钮｜已发送 1 条回复", emit.call_args.args[2])
        self.assertNotIn("synthetic callback details", emit.call_args.args[2])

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
