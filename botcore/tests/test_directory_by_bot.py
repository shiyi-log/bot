"""验证 Telegram 目录按接收机器人记录公开资料和消息计数。"""

from datetime import timedelta
from unittest.mock import Mock, patch

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from botcore.bot.transport import TelegramTransport
from botcore.bot.updates import handle_update
from botcore.models import TelegramBot, TelegramBotUser, TelegramGroup, TelegramGroupMember, TelegramUser


class BotDirectoryTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.a = TelegramBot.objects.create(name="甲", welcome_enabled=False)
        self.b = TelegramBot.objects.create(name="乙", welcome_enabled=False)
        self.transport = Mock(spec=TelegramTransport)
        self.transport.telegram_bot_id = 101

    def receive(self, bot, sequence, *, user=42, chat=-8, title="群", name="发言人", **fields):
        update = {"update_id": sequence, "message": {
            "from": {"id": user, "first_name": name, "username": name, "language_code": "zh"},
            "chat": {"type": "supergroup", "id": chat, "title": title},
            **(fields or {"text": "消息"}),
        }}
        return handle_update(update, self.transport, bot)

    def rows(self, resource, bot, **query):
        response = self.client.get(f"/api/{resource}/", {"bot": bot.pk, **query})
        self.assertEqual(response.status_code, 200)
        return response.json()["results"]

    def test_shared_chat_and_sender_keep_bot_specific_snapshots_counts_and_search(self):
        for _ in range(2):
            self.receive(self.a, 1, title="原群", name="原名")
        self.receive(self.b, 1, title="改名后", name="新名")
        self.receive(self.b, 2, user=43, title="改名后", name="第二人")
        self.receive(self.b, 3, title="改名后", name="新名")
        sender = TelegramUser.objects.get(telegram_id=42)
        group = TelegramGroup.objects.get()
        self.assertEqual((sender.message_count, group.message_count), (3, 4))
        for bot, title, name, users, count, group_count in (
            (self.a, "原群", "原名", 1, 1, 1),
            (self.b, "改名后", "新名", 2, 2, 3),
        ):
            user_rows = self.rows("users", bot, ordering="-message_count", language_code="zh")
            self.assertEqual(len(user_rows), users)
            person = user_rows[0]
            self.assertEqual((person["id"], person["display_name"], person["message_count"]), (sender.pk, name, count))
            chat, = self.rows("groups", bot, search=title)
            self.assertEqual((chat["id"], chat["member_count"], chat["message_count"]), (group.pk, users, group_count))
            members = self.rows("members", bot, group=group.pk, search=title)
            self.assertEqual(len(members), users)
            for member in members:
                self.assertEqual((member["bot"], member["bot_name"], member["group_title"]), (bot.pk, bot.name, title))
            for resource, row in (("users", person), ("groups", chat)):
                self.assertEqual((row["bot"], row["bot_name"]), (bot.pk, bot.name))
                detail = self.client.get(f"/api/{resource}/{row['id']}/", {"bot": bot.pk})
                self.assertEqual(detail.json(), row)
        self.assertFalse(self.rows("users", self.a, search="新名"))
        self.assertFalse(self.rows("groups", self.a, search="改名后"))
        self.assertFalse(self.rows("members", self.a, search="改名后"))
        self.assertEqual(self.client.get("/api/groups/").json()["results"][0]["member_count"], 2)

    def test_private_user_keeps_cleared_profile_and_precise_id_when_other_bot_updates(self):
        telegram_id = 9_007_199_254_740_993
        for bot, sequence, profile in (
            (self.a, 1, {"username": "previous"}),
            (self.a, 2, {}),
            (self.b, 1, {"username": "new", "language_code": "en"}),
        ):
            handle_update({"update_id": sequence, "message": {
                "from": {"id": telegram_id, **profile}, "chat": {"id": telegram_id, "type": "private"},
                "text": "私聊",
            }}, self.transport, bot)
        a, = self.rows("users", self.a)
        b, = self.rows("users", self.b, language_code="en")
        self.assertEqual((a["id"], a["telegram_id"], a["display_name"]), (b["id"], str(telegram_id), str(telegram_id)))
        self.assertEqual((a["username"], a["message_count"]), ("", 2))
        self.assertEqual((b["username"], b["message_count"]), ("new", 1))
        self.assertFalse(self.rows("users", self.a, language_code="en"))
        self.assertFalse(self.rows("groups", self.a))
        legacy, = self.client.get("/api/users/").json()["results"]
        self.assertNotIn("bot", legacy)
        self.assertEqual((legacy["message_count"], legacy["display_name"]), (3, "new"))

    def test_non_speaking_group_updates_do_not_fabricate_members_or_other_bot_links(self):
        self.receive(self.a, 1, sender_chat={"id": -8}, text="匿名")
        self.receive(self.a, 2, new_chat_members=[{"id": 55, "first_name": "来宾"}])
        self.assertFalse(TelegramGroupMember.objects.exists())
        guest, = self.rows("users", self.a, search="来宾")
        self.assertEqual(guest["message_count"], 0)
        group, = self.rows("groups", self.a)
        self.assertEqual((group["message_count"], group["member_count"]), (2, 0))
        self.assertFalse(self.rows("groups", self.b))
        self.assertFalse(self.rows("users", self.b))
        self.assertEqual(self.client.get(f"/api/groups/{group['id']}/", {"bot": self.b.pk}).status_code, 404)
        for person in self.rows("users", self.a):
            self.assertEqual(self.client.get(f"/api/users/{person['id']}/", {"bot": self.b.pk}).status_code, 404)
        self.receive(self.a, 3)
        member = TelegramGroupMember.objects.get()
        self.assertEqual(self.client.get(f"/api/members/{member.pk}/", {"bot": self.b.pk}).status_code, 404)
        for resource in ("users", "groups", "members"):
            for query in ("bot=", "bot=0", "bot=-1", "bot=text", f"bot={1 << 63}", f"bot={self.a.pk}&bot={self.b.pk}"):
                with self.subTest(resource=resource, query=query):
                    self.assertEqual(self.client.get(f"/api/{resource}/?{query}").status_code, 400)

    def test_bot_seen_timestamps_and_ordering_ignore_other_bots_and_failed_updates(self):
        self.receive(self.a, 1)
        first = TelegramBotUser.objects.get()
        prior = timezone.now() - timedelta(days=1)
        TelegramBotUser.objects.filter(pk=first.pk).update(first_seen_at=prior, last_seen_at=prior)
        self.receive(self.a, 2)
        first.refresh_from_db()
        self.assertEqual(first.first_seen_at, prior)
        self.assertGreater(first.last_seen_at, prior)
        self.receive(self.a, 3, user=43, chat=-9)
        before = {key: self.rows(key, self.a) for key in ("users", "groups")}
        for sequence in (4, 5):
            self.receive(self.b, sequence)
        with patch("botcore.bot.updates._plan_replies", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.receive(self.a, 6, name="失败", title="失败")
        for key in ("users", "groups"):
            self.assertEqual(self.rows(key, self.a), before[key])
            self.assertEqual([row["message_count"] for row in self.rows(key, self.a, ordering="message_count")], [1, 2])
            self.assertEqual([row["telegram_id"] for row in before[key]], [43, 42] if key == "users" else [-9, -8])


class BotDirectoryMigrationTests(TransactionTestCase):
    @staticmethod
    def restore_schema():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_existing_members_prove_bot_group_links_without_assigning_unknown_groups(self):
        previous = [("botcore", "0029_telegrambotbutton_callback_text")]
        target = [("botcore", "0030_telegram_bot_directory")]
        self.addCleanup(self.restore_schema)
        before = MigrationExecutor(connection).migrate(previous).apps
        bots = before.get_model("botcore", "TelegramBot").objects
        users = before.get_model("botcore", "TelegramUser").objects
        links = before.get_model("botcore", "TelegramBotUser").objects
        groups = before.get_model("botcore", "TelegramGroup").objects
        members = before.get_model("botcore", "TelegramGroupMember").objects
        a, b = bots.create(name="甲"), bots.create(name="乙")
        sender = users.create(telegram_id=42, first_name="小王")
        other = users.create(telegram_id=43)
        group = groups.create(telegram_id=-10, group_type="group", title="原群", message_count=20)
        groups.create(telegram_id=-11, group_type="group", title="没有来源")
        links.create(bot=a, user=sender, message_count=6, private_seen=True)
        first = members.create(bot=a, user=sender, group=group, message_count=3)
        last = members.create(bot=a, user=other, group=group, message_count=2)
        members.create(bot=b, user=sender, group=group, message_count=1)
        after = MigrationExecutor(connection).migrate(target).apps
        scoped = after.get_model("botcore", "TelegramBotGroup").objects
        self.assertEqual(scoped.count(), 2)
        entry = scoped.get(bot_id=a.pk)
        self.assertEqual((entry.title, entry.message_count), ("原群", 5))
        self.assertEqual((entry.first_seen_at, entry.last_seen_at), (first.first_spoke_at, last.last_spoke_at))
        self.assertEqual(scoped.get(bot_id=b.pk).message_count, 1)
        link = after.get_model("botcore", "TelegramBotUser").objects.get()
        self.assertEqual((link.private_seen, link.message_count, link.first_name), (True, 6, "小王"))
        MigrationExecutor(connection).migrate(previous)
        self.assertEqual(groups.get(pk=group.pk).message_count, 20)
        self.assertEqual(links.get().message_count, 6)
        MigrationExecutor(connection).migrate(target)
        self.assertEqual(scoped.count(), 2)
