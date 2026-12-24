"""角色校验不信任请求参数。主责：曾子恒。"""
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.test import TestCase

from audit.models import AuditLog
from org.models import Role, User, WorkGroup
from org.permissions import require_manager
from org.services import RoleAssignmentError, assign_role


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
        self.assertEqual(log.before_state, f"user={self.player.pk} role={Role.PLAYER}")
        self.assertEqual(log.after_state, f"user={self.player.pk} role={Role.REFEREE}")
        self.assertEqual(log.ip, "127.0.0.1")
        self.assertEqual(log.actor_id, self.manager.id)

    def test_manager_cannot_demote_self(self):
        self.client.force_login(self.manager)
        for role in (Role.STAFF, Role.REFEREE, Role.PLAYER):
            with self.subTest(role=role):
                response = self.client.post(f"/org/users/{self.manager.pk}/role/", {"new_role": role})
                self.assertEqual(response.status_code, 400)
                self.manager.refresh_from_db()
                self.assertEqual(self.manager.role, Role.MANAGER)
        self.assertFalse(AuditLog.objects.filter(action="role_change").exists())

    def test_role_assignment_rolls_back_when_audit_fails(self):
        with patch("org.services.record", side_effect=RuntimeError("synthetic audit failure")):
            with self.assertRaises(RuntimeError):
                assign_role(self.manager, self.player, Role.REFEREE, {}, "127.0.0.1")
        self.player.refresh_from_db()
        self.assertEqual(self.player.role, Role.PLAYER)
        self.assertFalse(AuditLog.objects.filter(action="role_change").exists())

    def test_stale_target_role_is_rejected(self):
        stale = User.objects.get(pk=self.player.pk)
        assign_role(self.manager, self.player, Role.REFEREE, {}, "127.0.0.1")
        with self.assertRaises(RoleAssignmentError):
            assign_role(self.manager, stale, Role.STAFF, {}, "127.0.0.1")
        self.player.refresh_from_db()
        self.assertEqual(self.player.role, Role.REFEREE)
        self.assertEqual(AuditLog.objects.filter(action="role_change").count(), 1)

    def test_unauthorized_lookup_does_not_disclose_target_existence(self):
        for user in (self.staff, self.player):
            self.client.force_login(user)
            existing = self.client.post(f"/org/users/{self.manager.pk}/role/", {"new_role": Role.PLAYER})
            missing = self.client.post("/org/users/999999999/role/", {"new_role": Role.PLAYER})
            self.assertEqual(existing.status_code, 403)
            self.assertEqual(missing.status_code, 403)
            self.assertEqual(existing.json(), missing.json())
        self.manager.refresh_from_db()
        self.assertEqual(self.manager.role, Role.MANAGER)
