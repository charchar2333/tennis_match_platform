"""请假审批一致性与页面流程回归测试。"""
from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditLog
from leave.models import LeaveNotification, LeaveRequest, LeaveStatus
from leave.services import LeaveError, decide_leave, submit_leave
from matches.models import Fixture, Tournament
from org.models import Role, User, WorkGroup


class LeaveWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.group = WorkGroup.objects.create(name="甲组")
        other_group = WorkGroup.objects.create(name="乙组")
        cls.player = User.objects.create_user("player", role=Role.PLAYER, work_group=cls.group)
        cls.referee = User.objects.create_user("referee", role=Role.REFEREE, work_group=cls.group)
        cls.manager = User.objects.create_user("manager", role=Role.MANAGER, work_group=cls.group)
        cls.second_manager = User.objects.create_user("manager2", role=Role.MANAGER, work_group=cls.group)
        cls.outsider = User.objects.create_user("outsider", role=Role.MANAGER, work_group=other_group)
        cls.unassigned_manager = User.objects.create_user("unassigned", role=Role.MANAGER)
        now = timezone.now()
        tournament = Tournament.objects.create(
            name="春季网球赛", signup_start=now, signup_end=now, published=True,
        )
        cls.fixture = Fixture.objects.create(
            tournament=tournament, player_a=cls.player, player_b=cls.outsider,
            referee=cls.referee, schedule_published=True, scheduled_at=now,
        )
        cls.unpublished_fixture = Fixture.objects.create(
            tournament=tournament, player_a=cls.player, player_b=cls.outsider,
            court="未发布球场", schedule_published=False,
        )

    def _pending(self):
        return LeaveRequest.objects.create(
            applicant=self.player, fixture=self.fixture, reason="有课需要请假",
        )

    def test_stale_approval_cannot_replace_the_first_decision(self):
        leave = self._pending()
        stale = LeaveRequest.objects.get(pk=leave.pk)
        decide_leave(self.manager, leave, "approve", "", {}, "127.0.0.1")
        with self.assertRaises(LeaveError):
            decide_leave(self.second_manager, stale, "reject", "时间冲突", {}, "127.0.0.1")
        leave.refresh_from_db()
        self.assertEqual(leave.status, LeaveStatus.APPROVED)
        self.assertEqual(leave.reject_reason, "")
        self.assertEqual(AuditLog.objects.filter(action="leave_decide").count(), 1)

    def test_decision_rolls_back_when_audit_write_fails(self):
        leave = self._pending()
        with patch("leave.services.record", side_effect=RuntimeError("audit unavailable")):
            with self.assertRaises(RuntimeError):
                decide_leave(self.manager, leave, "reject", "时间冲突", {}, "127.0.0.1")
        leave.refresh_from_db()
        self.assertEqual(leave.status, LeaveStatus.PENDING)
        self.assertEqual(leave.reject_reason, "")

    def test_manager_permissions_are_rechecked_when_the_decision_is_written(self):
        leave = self._pending()
        stale_manager = User.objects.get(pk=self.manager.pk)
        User.objects.filter(pk=self.manager.pk).update(role=Role.STAFF)
        with self.assertRaises(LeaveError):
            decide_leave(stale_manager, leave, "approve", "", {}, "127.0.0.1")
        leave.refresh_from_db()
        self.assertEqual(leave.status, LeaveStatus.PENDING)
        self.assertFalse(AuditLog.objects.filter(action="leave_decide").exists())

    def test_submission_rolls_back_when_audit_write_fails(self):
        with patch("leave.services.record", side_effect=RuntimeError("audit unavailable")):
            with self.assertRaises(RuntimeError):
                submit_leave(self.player, self.fixture, "有课需要请假", {}, "127.0.0.1")
        self.assertFalse(LeaveRequest.objects.filter(applicant=self.player).exists())

    def test_unassigned_manager_cannot_view_or_approve_unassigned_request(self):
        self.player.work_group = None
        self.player.save(update_fields=["work_group"])
        leave = self._pending()
        self.client.force_login(self.unassigned_manager)
        self.assertEqual(self.client.get(reverse("leave-detail", args=[leave.pk])).status_code, 404)
        decision = self.client.post(reverse("leave-decide", args=[leave.pk]), {"action": "approve"})
        self.assertEqual(decision.status_code, 404)
        leave.refresh_from_db()
        self.assertEqual(leave.status, LeaveStatus.PENDING)

    def test_json_detail_includes_rejection_reason(self):
        leave = self._pending()
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("leave-decide", args=[leave.pk]),
            {"action": "reject", "reject_reason": "需要先协调场次"},
        )
        self.assertEqual(response.status_code, 200)
        self.client.force_login(self.player)
        detail = self.client.get(reverse("leave-detail", args=[leave.pk]))
        self.assertEqual(detail.json()["reject_reason"], "需要先协调场次")

    def test_detail_only_accepts_get(self):
        leave = self._pending()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.player)
        client.get(reverse("login"))
        url = reverse("leave-detail", args=[leave.pk])
        self.assertEqual(client.get(url).status_code, 200)
        response = client.post(url, HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value)
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response.headers["Allow"], "GET")

    def test_unassigned_applicants_cannot_create_a_leave_request(self):
        for applicant in (self.player, self.referee):
            applicant.work_group = None
            applicant.save(update_fields=["work_group"])
            self.client.force_login(applicant)
            for route in ("leave-submit", "leave-apply"):
                with self.subTest(role=applicant.role, route=route):
                    response = self.client.post(
                        reverse(route), {"fixture_id": self.fixture.pk, "reason": "需要请假"},
                    )
                    if route == "leave-submit":
                        self.assertEqual(response.status_code, 400)
                        self.assertEqual(response.json()["error"], "请联系管理员分配工作组后再申请")
                    else:
                        self.assertContains(response, "请联系管理员分配工作组后再申请", status_code=400)
        self.assertFalse(LeaveRequest.objects.exists())
        self.assertFalse(AuditLog.objects.filter(action="leave_submit").exists())
        self.assertFalse(LeaveNotification.objects.exists())

    def test_unassigned_workspace_guides_applicant_without_a_submission_form(self):
        self.player.work_group = None
        self.player.save(update_fields=["work_group"])
        self.client.force_login(self.player)
        response = self.client.get(reverse("leave-workspace"))
        self.assertContains(response, "请联系管理员分配工作组后再申请")
        self.assertNotContains(response, "提交请假申请")

    def test_existing_pending_request_enters_the_group_queue_after_assignment(self):
        self.player.work_group = None
        self.player.save(update_fields=["work_group"])
        leave = self._pending()
        self.client.force_login(self.manager)
        workspace = reverse("leave-workspace")
        self.assertNotContains(self.client.get(workspace), leave.reason)
        self.player.work_group = self.group
        self.player.save(update_fields=["work_group"])
        self.assertContains(self.client.get(workspace), leave.reason)
        response = self.client.post(reverse("leave-decide", args=[leave.pk]), {"action": "approve"})
        self.assertEqual(response.status_code, 200)
        leave.refresh_from_db()
        self.assertEqual(leave.status, LeaveStatus.APPROVED)

    def test_player_and_manager_complete_workflow_from_the_workspace(self):
        workspace = reverse("leave-workspace")
        self.client.force_login(self.player)
        self.assertContains(self.client.get(reverse("home")), workspace)
        page = self.client.get(workspace)
        self.assertContains(page, "春季网球赛")
        self.assertNotContains(page, "未发布球场")
        submitted = self.client.post(
            reverse("leave-apply"), {"fixture_id": self.fixture.pk, "reason": "课程 & 考试"},
        )
        self.assertRedirects(submitted, workspace)
        leave = self.player.leave_requests.get()
        self.assertEqual(leave.status, LeaveStatus.PENDING)

        self.client.force_login(self.outsider)
        self.assertNotContains(self.client.get(workspace), "新的请假申请")
        self.assertEqual(
            self.client.post(reverse("leave-review", args=[leave.pk]), {"action": "approve"}).status_code,
            404,
        )
        self.client.force_login(self.manager)
        inbox = self.client.get(workspace)
        self.assertContains(inbox, "新的请假申请")
        self.assertContains(inbox, "课程 &amp; 考试")
        invalid = self.client.post(reverse("leave-review", args=[leave.pk]), {"action": "reject"})
        self.assertContains(invalid, "驳回必须填写原因", status_code=400)
        result = self.client.post(
            reverse("leave-review", args=[leave.pk]),
            {"action": "reject", "reject_reason": "请先和对手协调"},
        )
        self.assertRedirects(result, workspace)
        self.assertNotContains(self.client.get(workspace), "课程 &amp; 考试")

        self.client.force_login(self.player)
        player_page = self.client.get(workspace)
        self.assertContains(player_page, "请假审批结果")
        self.assertContains(player_page, "已驳回")
        self.assertContains(player_page, "请先和对手协调")
        self.fixture.refresh_from_db()
        self.assertEqual(self.fixture.referee_id, self.referee.pk)

    def test_referee_can_apply_for_their_fixture_via_workspace(self):
        self.client.force_login(self.referee)
        response = self.client.post(
            reverse("leave-apply"), {"fixture_id": self.fixture.pk, "reason": "无法执裁"},
        )
        self.assertRedirects(response, reverse("leave-workspace"))
        self.assertTrue(self.referee.leave_requests.filter(fixture=self.fixture).exists())

    def test_workspace_writes_require_a_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.player)
        response = client.post(reverse("leave-apply"), {"fixture_id": self.fixture.pk, "reason": "有课"})
        self.assertEqual(response.status_code, 403)
        client.get(reverse("leave-workspace"))
        response = client.post(reverse("leave-apply"), {
            "fixture_id": self.fixture.pk, "reason": "有课",
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        })
        self.assertEqual(response.status_code, 302)
