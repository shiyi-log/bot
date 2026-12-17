"""验证 Bark 任务对模块开关的动态响应，不连接真实服务。"""

import asyncio
import os
from datetime import timedelta
from io import StringIO
from threading import Event
from unittest.mock import Mock, patch
from uuid import uuid4

from asgiref.sync import async_to_sync
from django.core.management import call_command
from django.db import DatabaseError
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from botcore.management.commands import deliver_bark_notifications as worker
from botcore.models import (
    BarkBinding, BarkPersonalNotice, ModuleSwitch, TelegramBot, TelegramLoginAccount, TelegramUser,
)
from botcore.services import bark_incoming
from botcore.services.bark_personal import deliver_personal_batch, queue_private_notice
from botcore.tests.test_bark_incoming import FakeClient, _event


def _binding():
    owner = TelegramUser.objects.create(telegram_id=500)
    bot = TelegramBot.objects.create(name="测试", telegram_id=777, enabled=True)
    account = TelegramLoginAccount.objects.create(
        phone="synthetic", telegram_id=owner.telegram_id, session_string="synthetic",
        status=TelegramLoginAccount.Status.LOGGED_IN,
    )
    before = timezone.now() - timedelta(minutes=1)
    return BarkBinding.objects.create(
        user=owner, bot=bot, telegram_bot_id=777, device_key="synthetic-device",
        private_account=account, enabled_since=before, private_since=before,
    )


@patch.dict(os.environ, ENABLE_BARK_NETWORK="1", ENABLE_TELEGRAM_ACCOUNT_NETWORK="1")
class BarkWorkerSwitchTests(TestCase):
    @override_settings(TRON_REDIS_URL="redis://isolated.invalid")
    def test_paused_lanes_keep_cleanup_and_skip_delivery_then_resume(self):
        with (
            patch.object(worker, "deliver_personal_batch", return_value={"failed": 0}) as personal,
            patch.object(worker, "deliver_monitor_batch", return_value={"failed": 0}) as monitor,
            patch.object(worker, "prune_personal_notices") as cleanup,
        ):
            switch = ModuleSwitch.objects.create(key="bark", enabled=False)
            call_command("deliver_bark_notifications", once=True, stdout=StringIO())
            cleanup.assert_called_once()
            personal.assert_not_called()
            monitor.assert_not_called()
            switch.delete()
            tron = ModuleSwitch.objects.create(key="tron", enabled=False)
            call_command("deliver_bark_notifications", once=True, stdout=StringIO())
            personal.assert_called_once()
            monitor.assert_not_called()
            tron.delete()
            call_command("deliver_bark_notifications", once=True, stdout=StringIO())
            monitor.assert_called_once()

    @override_settings(TRON_REDIS_URL="", REDIS_URL="")
    def test_paused_worker_prunes_only_expired_unleased_notices(self):
        binding = _binding()
        ModuleSwitch.objects.create(key="bark", enabled=False)
        now = timezone.now()
        expired = now - timedelta(days=2)
        notices = BarkPersonalNotice.objects
        owner = {"binding": binding, "version": binding.version}
        notices.create(**owner, message_id=1, received_at=expired, next_attempt_at=None)
        notices.create(**owner, message_id=2, received_at=expired, lease_id=uuid4(), next_attempt_at=expired)
        notices.create(**owner, message_id=3, received_at=now)
        lease = uuid4()
        notices.create(
            **owner, message_id=4, received_at=expired, lease_id=lease,
            next_attempt_at=now + timedelta(minutes=1), attempts=1,
        )
        with patch.object(worker, "deliver_personal_batch") as deliver:
            call_command("deliver_bark_notifications", once=True, stdout=StringIO(), stderr=StringIO())
            deliver.assert_not_called()
        self.assertCountEqual(
            notices.values_list("message_id", "lease_id", "attempts"), [(3, None, 0), (4, lease, 1)],
        )

    def test_worker_recovers_from_failed_read_and_stops_claims_during_batch(self):
        command = worker.Command()
        command._event = Mock()
        stop = Event()
        stop.wait = Mock()

        def deliver(*, stopping):
            self.assertFalse(stopping())
            self.assertTrue(stopping())
            stop.set()
            return {"sent": 1, "failed": 0}

        with (
            patch.object(worker, "module_enabled", side_effect=[DatabaseError(), False, True, True, False]),
            patch.object(worker.connections, "close_all"),
        ):
            command._loop("个人通知", deliver, stop)
        self.assertEqual(command._event.call_args_list[0].args[1], "bark.storage_failed")
        self.assertEqual(command._event.call_args_list[-1].args[1], "bark.batch_finished")

    def test_accounts_pause_retains_private_pending_but_allows_test(self):
        binding = _binding()
        args = {
            "account_id": binding.private_account_id, "telegram_user_id": 500,
            "received_at": timezone.now(),
        }
        self.assertTrue(queue_private_notice(**args, message_id=100))
        private = BarkPersonalNotice.objects.get()
        BarkPersonalNotice.objects.create(binding=binding, version=binding.version)
        send = Mock()
        bark = ModuleSwitch.objects.create(key="bark", enabled=False)
        self.assertFalse(any(deliver_personal_batch(stopping=lambda: False, send=send).values()))
        send.assert_not_called()
        bark.delete()
        switch = ModuleSwitch.objects.create(key="accounts", enabled=False)
        self.assertFalse(queue_private_notice(**args, message_id=101))
        self.assertEqual(deliver_personal_batch(stopping=lambda: False, send=send)["sent"], 1)
        self.assertIn("测试", send.call_args.kwargs["title"])
        private.refresh_from_db()
        self.assertEqual(private.attempts, 0)
        self.assertIsNone(private.lease_id)
        switch.delete()
        self.assertEqual(deliver_personal_batch(stopping=lambda: False, send=send)["sent"], 1)
        self.assertIn("私聊", send.call_args.kwargs["title"])


@patch.dict(os.environ, ENABLE_BARK_NETWORK="1", ENABLE_TELEGRAM_ACCOUNT_NETWORK="1")
class BarkListenerSwitchTests(TransactionTestCase):
    def test_listener_disconnects_when_disabled_and_reconnects_on_resume(self):
        _binding()
        stop = Event()
        client = FakeClient()

        async def live(handler):
            if client.connect.await_count == 1:
                await ModuleSwitch.objects.acreate(key="accounts", enabled=False)
                await handler(_event(sender=None))
                await handler(_event())
            else:
                await handler(_event(id=15))
                stop.set()
            await asyncio.Event().wait()

        async def disconnected():
            await ModuleSwitch.objects.filter(key="accounts").adelete()

        client.while_connected.side_effect = live
        client.disconnect.side_effect = disconnected
        emit = Mock()
        with (
            patch.object(bark_incoming, "REFRESH_SECONDS", 0.05),
            patch.object(bark_incoming.telegram_accounts, "prepare_listener_client", return_value=client),
        ):
            async_to_sync(asyncio.wait_for)(bark_incoming._supervise(stop, emit), timeout=4)
        self.assertEqual(client.disconnect.await_count, 2)
        client.get_entity.assert_not_awaited()
        self.assertEqual(BarkPersonalNotice.objects.get().message_id, 15)
        emit.assert_not_called()
