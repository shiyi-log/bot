from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from botcore.api.operator_access import OPERATOR_GROUP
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
