"""验证报价筛选原地更新消息的 Telegram 请求及重试语义。"""

import json
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs

from django.test import SimpleTestCase

from botcore.bot.transport import TelegramBotAPITransport, TelegramRateLimited, TelegramReplyRejected


class TelegramEditTextTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch("botcore.network.network_enabled", return_value=True))
        self.enterContext(patch("botcore.bot.transport.check_telegram_runtime"))
        self.transport = TelegramBotAPITransport("synthetic-edit-token", send_timeout=9)
        self.open = self.enterContext(patch("botcore.bot.transport.urllib.request.urlopen"))

    def test_edit_posts_text_entities_and_keyboard_to_original_message(self):
        self.open.return_value = BytesIO(b'{"ok": true, "result": {"message_id": 11}}')
        markup = {"inline_keyboard": [[{"text": "银行卡", "callback_data": "bank"}]]}
        entities = [{"type": "bold", "offset": 3, "length": 4}]
        self.transport.edit_message_text(-42, 11, "💎 6.50", markup, entities=entities)
        self.open.assert_called_once()
        self.assertEqual(self.open.call_args.args[0], f"{self.transport.base_url}/editMessageText")
        self.assertEqual(self.open.call_args.kwargs["timeout"], 9)
        form = parse_qs(self.open.call_args.kwargs["data"].decode())
        self.assertEqual(form["chat_id"], ["-42"])
        self.assertEqual(form["message_id"], ["11"])
        self.assertEqual(form["text"], ["💎 6.50"])
        self.assertEqual(json.loads(form["reply_markup"][0]), markup)
        self.assertEqual(json.loads(form["entities"][0]), entities)

    def prepare_error(self, status, description, http):
        body = BytesIO(json.dumps({
            "ok": False, "error_code": status, "description": description, "parameters": {"retry_after": 23},
        }).encode())
        self.open.side_effect = (
            HTTPError(self.transport.base_url, status, "private detail", None, body) if http else None
        )
        self.open.return_value = body

    def test_only_an_unchanged_edit_is_idempotent(self):
        description = "Bad Request: message is not modified: specified new message content is identical"
        for http in (False, True):
            with self.subTest(http=http):
                self.prepare_error(400, description, http)
                self.assertIsNone(self.transport.edit_message_text(42, 11, "已更新"))
                self.prepare_error(403, description, http)
                with self.assertRaises(TelegramReplyRejected):
                    self.transport.edit_message_text(42, 11, "无权限")
                self.prepare_error(400, description, http)
                with self.assertRaises(TelegramReplyRejected):
                    self.transport.send_message(42, "普通消息")

    def test_rejection_and_rate_limit_keep_existing_semantics_and_hide_response(self):
        for http in (False, True):
            for status in (400, 403, 429):
                with self.subTest(http=http, status=status):
                    self.prepare_error(status, "private description", http)
                    error = TelegramRateLimited if status == 429 else TelegramReplyRejected
                    with self.assertRaises(error) as raised:
                        self.transport.edit_message_text(42, 11, "新报价")
                    self.assertNotIn("private", str(raised.exception))
                    self.assertNotIn("synthetic-edit-token", str(raised.exception))
                    if status == 429:
                        self.assertEqual(raised.exception.retry_after, 23)
                    else:
                        self.assertEqual(raised.exception.status_code, status)

    def test_timeout_is_not_a_confirmed_edit(self):
        self.open.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.transport.edit_message_text(42, 11, "新报价")
