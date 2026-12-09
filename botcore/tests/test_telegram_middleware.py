from functools import partial
from typing import Any
from unittest.mock import Mock

from django.test import SimpleTestCase

from botcore.models import TelegramBot
from botcore.services.telegram import TelegramTransport, UpdateResult
from botcore.services.telegram_middleware import (
    TelegramUpdateHandler,
    compose_update_handler,
    log_processed_message,
)


class TelegramUpdateMiddlewareTests(SimpleTestCase):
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
        handler = compose_update_handler(terminal, [partial(log_processed_message, emit=emit)])
        update = {"update_id": 8}
        transport = Mock(spec=TelegramTransport)
        bot = TelegramBot(id=3)

        with self.assertRaises(TimeoutError) as raised:
            handler(update, transport, bot=bot)

        self.assertIs(raised.exception, failure)
        terminal.assert_called_once_with(update, transport, bot=bot)
        emit.assert_not_called()
