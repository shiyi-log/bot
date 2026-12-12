from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.test import TransactionTestCase

from botcore.api.operator_access import COMMERCE_REVIEWER_GROUP, OPERATOR_GROUP, READ_ONLY_GROUP


class BackofficeGroupSeedTests(TransactionTestCase):
    def test_migrate_initializes_groups_without_changing_history_or_existing_memberships(self):
        role_names = (READ_ONLY_GROUP, OPERATOR_GROUP, COMMERCE_REVIEWER_GROUP)
        Group.objects.filter(name__in=role_names).delete()
        reviewer_group = Group.objects.create(name=COMMERCE_REVIEWER_GROUP)
        unrelated_group = Group.objects.create(name="现有工作组")
        reviewer = get_user_model().objects.create_user(username="existing-reviewer")
        reviewer.groups.add(reviewer_group, unrelated_group)
        recorder = MigrationRecorder(connection)
        applied = recorder.applied_migrations()

        for _ in range(2):
            call_command("migrate", interactive=False, verbosity=0)
            self.assertCountEqual(Group.objects.filter(name__in=role_names).values_list("name", flat=True), role_names)
            self.assertEqual(Group.objects.get(name=COMMERCE_REVIEWER_GROUP).pk, reviewer_group.pk)
            self.assertCountEqual(
                reviewer.groups.values_list("name", flat=True), [COMMERCE_REVIEWER_GROUP, "现有工作组"],
            )
            self.assertFalse(Group.objects.filter(name__in=role_names, permissions__isnull=False).exists())
            self.assertEqual(recorder.applied_migrations(), applied)

    def test_existing_collation_alias_does_not_grant_role_or_leave_partial_seed(self):
        role_names = (READ_ONLY_GROUP, OPERATOR_GROUP, COMMERCE_REVIEWER_GROUP)
        Group.objects.filter(name__in=role_names).delete()
        alias = Group.objects.create(name=COMMERCE_REVIEWER_GROUP.lower())
        if not Group.objects.filter(name=COMMERCE_REVIEWER_GROUP).exists():
            self.skipTest("该数据库的组名比较区分大小写。")
        reviewer = get_user_model().objects.create_user(username="alias-member")
        reviewer.groups.add(alias)

        with self.assertRaisesRegex(CommandError, "后台角色组.*冲突"):
            call_command("migrate", interactive=False, verbosity=0)

        self.assertFalse(Group.objects.filter(name__in=role_names[:2]).exists())
        self.assertEqual(reviewer.groups.get().name, COMMERCE_REVIEWER_GROUP.lower())
