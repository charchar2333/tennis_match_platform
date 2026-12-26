"""请假状态与对象级读取。主责：卢杨鹏。"""
from django.test import TestCase

from audit.models import AuditLog
from leave.models import LeaveStatus
from leave.services import LeaveError, decide_leave
from matches.models import Fixture, Tournament
from org.models import Role, User, WorkGroup
from django.utils import timezone


class LeaveTests(TestCase):
    def setUp(self):
        self.group = WorkGroup.objects.create(name="甲组")
        self.other_group = WorkGroup.objects.create(name="乙组")
        self.player = self._user("lp", Role.PLAYER, self.group)
        self.opponent = self._user("lo", Role.PLAYER, self.group)
        self.manager = self._user("lm", Role.MANAGER, self.group)
        self.outsider = self._user("lx", Role.MANAGER, self.other_group)
        now = timezone.now()
        event = Tournament.objects.create(
            name="请假赛",
            signup_start=now,
            signup_end=now,
            published=True,
        )
        self.fixture = Fixture.objects.create(
            tournament=event,
            player_a=self.player,
            player_b=self.opponent,
            schedule_published=True,
        )

    def _user(self, name, role, group):
        user = User.objects.create_user(name, password="player123")
        user.role = role
        user.work_group = group
        user.save()
        return user

    def _submit(self):
        self.client.force_login(self.player)
        response = self.client.post(
            "/leave/submit/",
            {"fixture_id": self.fixture.id, "reason": "秘密事由"},
        )
        self.assertEqual(response.status_code, 200)
        return response.json()["id"]

    def test_direct_status_does_not_approve(self):
        self.client.force_login(self.player)
        response = self.client.post(
            "/leave/submit/",
            {
                "fixture_id": self.fixture.id,
                "reason": "秘密事由",
                "status": LeaveStatus.APPROVED,
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.player.leave_requests.exists())

    def test_other_user_gets_404_without_reason(self):
        leave_id = self._submit()
        self.client.force_login(self.opponent)
        response = self.client.get(f"/leave/{leave_id}/")
        self.assertEqual(response.status_code, 404)
        self.assertNotContains(response, "秘密事由", status_code=404)
        missing = self.client.get("/leave/999999/")
        self.assertEqual(missing.status_code, 404)

    def test_reject_without_reason_stays_pending(self):
        leave_id = self._submit()
        self.client.force_login(self.manager)
        response = self.client.post(f"/leave/{leave_id}/decide/", {"action": "reject"})
        self.assertEqual(response.status_code, 400)
        leave = self.player.leave_requests.get()
        self.assertEqual(leave.status, LeaveStatus.PENDING)

    def test_other_group_manager_gets_404(self):
        leave_id = self._submit()
        self.client.force_login(self.outsider)
        response = self.client.post(
            f"/leave/{leave_id}/decide/",
            {"action": "approve"},
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            self.player.leave_requests.get().status,
            LeaveStatus.PENDING,
        )

    def test_player_cannot_approve_own_leave(self):
        leave_id = self._submit()
        self.client.force_login(self.player)
        response = self.client.post(
            f"/leave/{leave_id}/decide/",
            {"action": "approve"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            self.player.leave_requests.get().status,
            LeaveStatus.PENDING,
        )

    def test_approval_writes_before_and_after(self):
        leave_id = self._submit()
        self.client.force_login(self.manager)
        response = self.client.post(
            f"/leave/{leave_id}/decide/",
            {"action": "approve"},
        )
        self.assertEqual(response.status_code, 200)
        leave = self.player.leave_requests.get()
        self.assertEqual(leave.status, LeaveStatus.APPROVED)
        self.fixture.refresh_from_db()
        self.assertIsNone(self.fixture.referee_id)
        log = AuditLog.objects.get(action="leave_decide")
        self.assertEqual(log.before_state, f"leave={leave.pk} status={LeaveStatus.PENDING}")
        self.assertEqual(log.after_state, f"leave={leave.pk} status={LeaveStatus.APPROVED}")
        self.assertEqual(log.ip, "127.0.0.1")

    def test_missing_work_group_denies_manager_access(self):
        leave_id = self._submit()
        for manager_group, player_group in (
            (None, None),
            (None, self.group),
            (self.group, None),
        ):
            with self.subTest(manager_group=manager_group, player_group=player_group):
                self.manager.work_group = manager_group
                self.manager.save(update_fields=["work_group"])
                self.player.work_group = player_group
                self.player.save(update_fields=["work_group"])
                leave = self.player.leave_requests.get(pk=leave_id)

                self.client.force_login(self.player)
                self.assertEqual(self.client.get(f"/leave/{leave_id}/").status_code, 200)
                self.client.force_login(self.manager)
                detail = self.client.get(f"/leave/{leave_id}/")
                self.assertNotContains(detail, leave.reason, status_code=404)
                decision = self.client.post(f"/leave/{leave_id}/decide/", {"action": "approve"})
                self.assertEqual(decision.status_code, 404)
                with self.assertRaises(LeaveError):
                    decide_leave(self.manager, leave, "approve", "", {}, "127.0.0.1")

                leave.refresh_from_db()
                self.assertEqual(leave.status, LeaveStatus.PENDING)
                self.assertFalse(AuditLog.objects.filter(action="leave_decide").exists())
