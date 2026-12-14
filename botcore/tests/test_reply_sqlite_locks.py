"""验证 SQLite 临时锁只重试回执写入，外部发送保持一次。"""

import sqlite3
from unittest import skipUnless
from unittest.mock import Mock, patch

from django.db import OperationalError, connection
from django.db.models import QuerySet
from django.test import TransactionTestCase

from botcore.bot.updates import handle_update
from botcore.models import TelegramBot, TelegramUpdateReceipt, TelegramUser


def sqlite_error(code):
    cause = sqlite3.OperationalError("synthetic sqlite failure")
    cause.sqlite_errorcode = code
    error = OperationalError(str(cause))
    error.__cause__ = cause
    return error


@skipUnless(connection.vendor == "sqlite", "仅验证 SQLite 的写入锁竞争。")
class ReplyLockTests(TransactionTestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="回执测试", telegram_id=17, enabled=True)
        self.transport = Mock(telegram_bot_id=17)
        self.update = {"update_id": 41, "message": {
            "from": {"id": 42}, "chat": {"id": 42, "type": "private"}, "text": "/start",
        }}

    def send(self):
        return handle_update(self.update, self.transport, bot=self.bot)

    def assert_confirmed_once(self):
        receipt = TelegramUpdateReceipt.objects.get()
        self.assertEqual(receipt.pending_replies, [])
        self.assertIsNone(receipt.send_lease_id)
        self.assertIsNone(receipt.send_lease_until)
        self.assertEqual(self.send().replies_sent, 0)
        self.transport.send_message.assert_called_once()
        self.assertEqual(TelegramUser.objects.get().message_count, 1)

    def test_keyboard_write_lock_retries_whole_confirmation_after_rollback(self):
        with patch("botcore.bot.updates.confirm_sent_keyboard", side_effect=[
            sqlite_error(sqlite3.SQLITE_LOCKED_SHAREDCACHE), None,
        ]) as confirm:
            self.assertEqual(self.send().replies_sent, 1)
        self.assertEqual(confirm.call_count, 2)
        self.assert_confirmed_once()

    def test_busy_release_does_not_leave_lease_or_repeat_delivery(self):
        update = QuerySet.update
        attempts = []

        def busy_once(query, **fields):
            if query.model is TelegramUpdateReceipt and fields.get("send_lease_id", 1) is None:
                attempts.append(1)
                if len(attempts) == 1:
                    raise sqlite_error(sqlite3.SQLITE_BUSY)
            return update(query, **fields)

        with patch.object(QuerySet, "update", busy_once):
            self.assertEqual(self.send().replies_sent, 1)
        self.assertEqual(len(attempts), 2)
        self.assert_confirmed_once()

    def test_other_storage_errors_are_not_retried(self):
        with patch("botcore.bot.updates.confirm_sent_keyboard", side_effect=sqlite_error(sqlite3.SQLITE_IOERR)) as confirm:
            with self.assertRaises(OperationalError):
                self.send()
        confirm.assert_called_once()
        self.transport.send_message.assert_called_once()
        self.assertIsNone(TelegramUpdateReceipt.objects.get().send_lease_id)

    def test_persistent_lock_exhausts_budget_without_resending(self):
        with (
            patch("botcore.bot.updates.confirm_sent_keyboard", side_effect=sqlite_error(sqlite3.SQLITE_LOCKED)) as confirm,
            patch("botcore.bot.updates.time.sleep") as sleep,
            self.assertRaises(OperationalError),
        ):
            self.send()
        self.assertEqual(confirm.call_count, 6)
        self.assertEqual(sleep.call_count, 5)
        self.transport.send_message.assert_called_once()
        receipt = TelegramUpdateReceipt.objects.get()
        self.assertIsNone(receipt.send_lease_id)
        self.assertEqual(len(receipt.pending_replies), 1)
