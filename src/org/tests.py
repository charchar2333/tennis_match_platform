"""角色校验不信任请求参数。主责：曾子恒。"""
from django.core.exceptions import PermissionDenied
from django.test import TestCase

from audit.models import AuditLog
from org.models import Role, User, WorkGroup
from org.permissions import require_manager
from org.services import assign_role


class RolePermissionTests(TestCase):
    def setUp(self):
        self.group = WorkGroup.objects.create(name="网球队")
        self.manager = User.objects.create_user("manager1", password="manager12")
        self.manager.role = Role.MANAGER
        self.manager.work_group = self.group
        self.manager.save()
        self.staff = User.objects.create_user("staff1", password="staff1234")
        self.staff.role = Role.STAFF
        self.staff.work_group = self.group
        self.staff.save()
        self.player = User.objects.create_user("player1", password="player123")
        self.player.role = Role.PLAYER
        self.player.work_group = self.group
        self.player.save()

    def test_posted_role_does_not_grant_manager(self):
        payload = {"role": Role.MANAGER}
        with self.assertRaises(PermissionDenied):
            require_manager(self.staff)
        self.assertEqual(payload["role"], Role.MANAGER)
        self.staff.refresh_from_db()
        self.assertEqual(self.staff.role, Role.STAFF)

    def test_staff_cannot_assign_role_over_http(self):
        self.client.force_login(self.staff)
        response = self.client.post(
            f"/org/users/{self.player.id}/role/",
            {"new_role": Role.MANAGER, "role": Role.MANAGER},
        )
        self.assertEqual(response.status_code, 403)
        self.player.refresh_from_db()
        self.assertEqual(self.player.role, Role.PLAYER)

    def test_manager_assigns_role_and_writes_audit(self):
        assign_role(self.manager, self.player, Role.REFEREE, {}, "127.0.0.1")
        self.player.refresh_from_db()
        self.assertEqual(self.player.role, Role.REFEREE)
        log = AuditLog.objects.get(action="role_change")
        self.assertEqual(log.before_state, Role.PLAYER)
        self.assertEqual(log.after_state, Role.REFEREE)
        self.assertEqual(log.ip, "127.0.0.1")
        self.assertEqual(log.actor_id, self.manager.id)
