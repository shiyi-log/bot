from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from botcore.api.operator_access import BACKOFFICE_ROLE_PERMISSIONS, OPERATOR_GROUP
from botcore.models import ModuleSwitch


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
class StaffApiTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("staff-admin", password="synthetic-admin-password")
        self.operator = get_user_model().objects.create_user("staff-operator", password="synthetic-operator-password", is_staff=True)
        self.operator.groups.add(Group.objects.get(name=OPERATOR_GROUP))
        self.client = APIClient()
        self.client.force_login(self.admin)

    def test_create_update_and_deactivate_staff(self):
        created = self.client.post("/api/staff/", {
            "username": "new-employee", "name": "新员工", "email": "employee@example.test",
            "password": "synthetic-employee-password", "roles": [OPERATOR_GROUP],
        }, format="json")
        self.assertEqual(created.status_code, 201)
        payload = created.json()
        self.assertEqual(payload["roles"], [OPERATOR_GROUP])
        employee = get_user_model().objects.get(username="new-employee")
        self.assertTrue(employee.check_password("synthetic-employee-password"))
        self.assertTrue(employee.is_staff)

        changed = self.client.patch(f"/api/staff/{employee.pk}/", {
            "name": "更新姓名", "roles": [], "password": "synthetic-updated-password",
        }, format="json")
        self.assertEqual(changed.status_code, 200)
        employee.refresh_from_db()
        self.assertEqual(employee.first_name, "更新姓名")
        self.assertFalse(employee.groups.exists())
        self.assertTrue(employee.check_password("synthetic-updated-password"))

        deactivated = self.client.delete(f"/api/staff/{employee.pk}/")
        self.assertEqual(deactivated.status_code, 204)
        employee.refresh_from_db()
        self.assertFalse(employee.is_active)

    def test_active_superuser_flag_is_independent_of_search_and_page(self):
        empty = self.client.get("/api/staff/", {"search": "not-a-member"}).json()
        self.assertEqual(empty["results"], [])
        self.assertIs(empty["has_active_superuser"], True)
        page = self.client.get("/api/staff/", {"page_size": 1, "page": 2}).json()
        self.assertEqual([row["id"] for row in page["results"]], [self.operator.pk])
        self.assertIs(page["has_active_superuser"], True)

    @override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=False)
    def test_only_active_named_staff_superusers_count(self):
        local = APIClient()
        for active, staff, username in ((False, True, "inactive"), (True, False, "nonstaff"), (True, True, "   ")):
            with self.subTest(active=active, staff=staff, username=username):
                get_user_model().objects.filter(pk=self.admin.pk).update(
                    is_active=active, is_staff=staff, username=username,
                )
                self.assertIs(local.get("/api/staff/").json()["has_active_superuser"], False)

    @override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=False)
    def test_local_access_cannot_change_superuser_but_signed_in_admin_can(self):
        local = APIClient(enforce_csrf_checks=True)
        session = local.get("/api/backoffice/session/").json()
        self.assertTrue(session["local_access"])
        local.credentials(HTTP_X_CSRFTOKEN=session["csrf_token"])
        ordinary = local.patch(f"/api/staff/{self.operator.pk}/", {"name": "普通员工"}, format="json")
        self.assertEqual(ordinary.status_code, 200)
        url = f"/api/staff/{self.admin.pk}/"
        self.assertIs(local.get(url).json()["is_superuser"], True)
        data = {"username": self.admin.username, "password": "synthetic-change-password", "name": "被拒绝"}
        self.assertEqual(local.patch(url, data, format="json").status_code, 403)
        self.assertEqual(local.put(url, data, format="json").status_code, 403)
        self.assertEqual(local.delete(url).status_code, 403)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)
        self.assertTrue(self.admin.check_password("synthetic-admin-password"))
        self.assertEqual(self.admin.first_name, "")
        self.assertEqual(self.client.patch(url, {"name": "已登录超管"}, format="json").status_code, 200)

    @override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=False)
    def test_local_staff_writes_cannot_grant_superuser_through_roles_or_flag(self):
        local = APIClient()
        created = local.post("/api/staff/", {
            "username": "local-employee", "password": "synthetic-employee-password",
            "is_superuser": True, "roles": [OPERATOR_GROUP],
        }, format="json")
        self.assertEqual(created.status_code, 201)
        self.assertIs(created.json()["is_superuser"], False)
        url = f"/api/staff/{created.json()['id']}/"
        changed = local.patch(url, {
            "is_superuser": True, "roles": list(BACKOFFICE_ROLE_PERMISSIONS),
        }, format="json")
        self.assertEqual(changed.status_code, 200)
        self.assertCountEqual(changed.json()["roles"], BACKOFFICE_ROLE_PERMISSIONS)
        self.assertIs(changed.json()["is_superuser"], False)
        employee = get_user_model().objects.get(pk=created.json()["id"])
        self.assertFalse(employee.is_superuser)
        self.client.force_login(employee)
        self.assertEqual(self.client.get("/api/staff/").status_code, 403)
        self.assertEqual(local.delete(url).status_code, 204)

    def test_requires_staff_manage_capability_and_preserves_current_admin(self):
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get("/api/staff/").status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.delete(f"/api/staff/{self.admin.pk}/").status_code, 400)
        self.assertEqual(self.client.patch(f"/api/staff/{self.admin.pk}/", {"is_active": False}, format="json").status_code, 400)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)

    def test_staff_module_switch_blocks_api(self):
        ModuleSwitch.objects.create(key="staff", enabled=False)
        self.assertEqual(self.client.get("/api/staff/").status_code, 403)
        self.assertEqual(self.client.get("/api/staff/").json()["code"], "module_disabled")
