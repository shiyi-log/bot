from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import TestCase, override_settings
from django.urls import reverse


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
class BackofficeAdminSiteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.admin = users.create_superuser(username="root-admin")
        cls.reviewer = users.create_user(username="reviewer", is_staff=True)
        cls.staff = users.create_user(username="legacy-staff", is_staff=True)
        cls.reviewer.groups.add(Group.objects.get_or_create(name="Bot 商城审核")[0])
        user_permissions = Permission.objects.filter(
            content_type__app_label="auth", codename__in=["view_user", "change_user"],
        )
        cls.reviewer.user_permissions.add(*user_permissions)
        cls.staff.user_permissions.add(*user_permissions)

    def test_reviewer_cannot_use_legacy_permissions_to_read_or_modify_users(self):
        self.client.force_login(self.reviewer)
        index = self.client.get(reverse("admin:index"))
        self.assertEqual(index.status_code, 200)
        self.assertContains(index, reverse("admin:botcore_shoprechargerequest_changelist"))
        self.assertNotContains(index, reverse("admin:auth_user_changelist"))
        self.assertEqual(self.client.get(reverse("admin:auth_user_changelist")).status_code, 403)
        change_user = reverse("admin:auth_user_change", args=[self.reviewer.pk])
        self.assertEqual(self.client.post(change_user, {"is_superuser": "on"}).status_code, 403)
        self.reviewer.refresh_from_db()
        self.assertFalse(self.reviewer.is_superuser)

    def test_formal_admin_rejects_legacy_staff_and_allows_superuser(self):
        users_url = reverse("admin:auth_user_changelist")
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(users_url).status_code, 403)

        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(users_url).status_code, 200)

    @override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=False)
    def test_development_keeps_existing_django_staff_permissions(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("admin:auth_user_changelist")).status_code, 200)
