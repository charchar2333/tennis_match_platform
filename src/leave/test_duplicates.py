"""重复请假与并发审批回归。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.db import connection, connections
from django.db.models import Exists
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditLog
from leave.models import LeaveNotification, LeaveRequest, LeaveRole, LeaveStatus
from leave.services import LeaveError, decide_leave, submit_leave
from matches.models import Fixture, Registration, Tournament
from matches.leave_bridge import active_absent_user_ids, active_leave_subquery, has_approved_leave_conflict
from matches.services import save_fixture
from org.models import Role, User, WorkGroup


def make_data():
    group = WorkGroup.objects.create(name="请假复测组")
    player = User.objects.create_user("player", role=Role.PLAYER, work_group=group)
    opponent = User.objects.create_user("opponent", role=Role.PLAYER, work_group=group)
    referee = User.objects.create_user("referee", role=Role.REFEREE, work_group=group)
    manager = User.objects.create_user("manager", role=Role.MANAGER, work_group=group)
    now = timezone.now()
    event = Tournament.objects.create(
        name="复测赛", signup_start=now, signup_end=now + timedelta(hours=1), published=True,
    )
    fixture = Fixture.objects.create(
        tournament=event, player_a=player, player_b=opponent, referee=referee,
        schedule_published=True, scheduled_at=now + timedelta(days=1),
    )
    return player, opponent, referee, manager, fixture


class DuplicateLeaveTests(TestCase):
    def setUp(self):
        self.player, self.opponent, self.referee, self.manager, self.fixture = make_data()
        self.payload = {"fixture_id": self.fixture.pk, "reason": "课程冲突"}

    def _submit(self, applicant=None):
        return submit_leave(applicant or self.player, self.fixture, "课程冲突", {}, "127.0.0.1")

    def _counts(self):
        return (
            LeaveRequest.objects.count(), LeaveNotification.objects.count(),
            AuditLog.objects.filter(action="leave_submit").count(),
            AuditLog.objects.filter(action="leave_decide").count(),
        )

    def test_workspace_uses_current_platform_title(self):
        for user in (self.player, self.referee, self.manager):
            with self.subTest(role=user.role):
                self.client.force_login(user)
                page = self.client.get(reverse("leave-workspace"))
                self.assertContains(page, "<title>请假管理 · 校网球社</title>")
                self.assertNotContains(page, "校内网球赛事管理平台")

    def test_pending_and_approved_requests_block_both_submission_routes(self):
        for applicant in (self.player, self.referee):
            self.client.force_login(applicant)
            leave = self._submit(applicant)
            for state in (LeaveStatus.PENDING, LeaveStatus.APPROVED):
                if state == LeaveStatus.APPROVED:
                    decide_leave(self.manager, leave, "approve", "", {}, "127.0.0.1")
                counts = self._counts()
                with self.subTest(role=applicant.role, state=state):
                    page = self.client.get(reverse("leave-workspace"))
                    self.assertNotContains(page, f'value="{self.fixture.pk}:')
                    self.assertContains(page, leave.get_status_display())
                    for route in ("leave-submit", "leave-apply"):
                        resp = self.client.post(reverse(route), self.payload)
                        if route == "leave-submit":
                            self.assertEqual(resp.status_code, 400)
                            self.assertIn("已有待审批或已批准的请假申请", resp.json()["error"])
                        else:
                            self.assertContains(resp, "已有待审批或已批准的请假申请", status_code=400)
                    self.assertEqual(self._counts(), counts)

    def test_rejected_request_allows_new_submission(self):
        old = self._submit()
        decide_leave(self.manager, old, "reject", "需要补充材料", {}, "127.0.0.1")
        self.client.force_login(self.player)
        self.assertContains(self.client.get(reverse("leave-workspace")), f'value="{self.fixture.pk}:')
        self.assertEqual(self.client.post(reverse("leave-apply"), self.payload).status_code, 302)
        old.refresh_from_db()
        self.assertEqual(old.status, LeaveStatus.REJECTED)
        self.assertEqual(LeaveRequest.objects.filter(status=LeaveStatus.PENDING).count(), 1)

    def test_rescheduled_fixture_allows_new_request_and_preserves_history(self):
        old = self._submit()
        decide_leave(self.manager, old, "approve", "", {}, "127.0.0.1")
        original_time = old.original_start
        self.fixture.scheduled_at += timedelta(days=2)
        self.fixture.save(update_fields=["scheduled_at"])
        self.client.force_login(self.player)
        self.assertContains(self.client.get(reverse("leave-workspace")), f'value="{self.fixture.pk}:')
        new = self._submit()
        decide_leave(self.manager, new, "approve", "", {}, "127.0.0.1")
        old.refresh_from_db()
        self.assertEqual(old.original_start, original_time)
        self.assertEqual(new.original_start, self.fixture.scheduled_at)
        self.assertEqual(LeaveRequest.objects.filter(status=LeaveStatus.APPROVED).count(), 2)

    def test_distinct_applicants_and_fixtures_are_independent(self):
        for user in (self.player, self.opponent, self.referee):
            leave = self._submit(user)
            decide_leave(self.manager, leave, "approve", "", {}, "127.0.0.1")
        another = Fixture.objects.create(
            tournament=self.fixture.tournament, player_a=self.player, player_b=self.opponent,
            scheduled_at=self.fixture.scheduled_at, schedule_published=True,
        )
        submit_leave(self.player, another, "另一场请假", {}, "127.0.0.1")
        self.assertEqual(self._counts(), (4, 7, 4, 3))

    def test_legacy_duplicate_cannot_be_approved_but_can_be_rejected(self):
        first = self._submit()
        # 旧版本可能留下同一时段的多个待审批单。
        other = LeaveRequest.objects.create(
            applicant=self.player, fixture=self.fixture, reason="历史重复单",
        )
        decide_leave(self.manager, first, "approve", "", {}, "127.0.0.1")
        counts = self._counts()
        self.client.force_login(self.manager)
        for route in ("leave-decide", "leave-review"):
            resp = self.client.post(reverse(route, args=[other.pk]), {"action": "approve"})
            if route == "leave-decide":
                self.assertEqual(resp.status_code, 400)
                self.assertIn("已有已批准的请假申请", resp.json()["error"])
            else:
                self.assertContains(resp, "已有已批准的请假申请", status_code=400)
        self.assertEqual(self._counts(), counts)
        other.refresh_from_db()
        self.assertEqual(other.status, LeaveStatus.PENDING)
        self.assertEqual(self.client.post(reverse("leave-review", args=[other.pk]), {
            "action": "reject", "reject_reason": "重复申请",
        }).status_code, 302)
        other.refresh_from_db()
        self.assertEqual(other.status, LeaveStatus.REJECTED)

    def test_historical_approved_duplicates_are_preserved(self):
        old = self._submit()
        decide_leave(self.manager, old, "approve", "", {}, "127.0.0.1")
        duplicate = LeaveRequest.objects.create(
            applicant=self.player, fixture=self.fixture, reason="历史获批重复单",
            status=LeaveStatus.APPROVED,
        )
        before = self._counts()
        with self.assertRaisesMessage(LeaveError, "已有待审批或已批准的请假申请"):
            self._submit()
        self.assertEqual(self._counts(), before)
        self.assertEqual(
            set(LeaveRequest.objects.filter(status=LeaveStatus.APPROVED).values_list("pk", flat=True)),
            {old.pk, duplicate.pk},
        )

    def test_stale_fixture_snapshot_rejects_without_new_records(self):
        Fixture.objects.filter(pk=self.fixture.pk).update(
            scheduled_at=self.fixture.scheduled_at + timedelta(days=1),
        )
        with self.assertRaisesMessage(LeaveError, "场次时间已更新"):
            self._submit()
        self.assertEqual(self._counts(), (0, 0, 0, 0))

    def test_original_role_and_time_survive_role_change_and_reschedule(self):
        old_start = self.fixture.scheduled_at
        for user, role in ((self.player, LeaveRole.PLAYER), (self.referee, LeaveRole.REFEREE)):
            request = self._submit(user)
            self.assertEqual(request.original_start, old_start)
            self.assertEqual(request.original_role, role)
            self.assertFalse(request.snapshot_inferred)
            decide_leave(self.manager, request, "approve", "", {}, "127.0.0.1")
        staff = User.objects.create_user("staff", role=Role.STAFF, work_group=self.player.work_group)
        for user in (self.player, self.opponent):
            Registration.objects.create(player=user, tournament=self.fixture.tournament)
        self.assertEqual(active_absent_user_ids(self.fixture), {self.player.pk, self.referee.pk})
        new_time = old_start + timedelta(hours=2)
        save_fixture(
            staff, self.fixture.tournament, player_a=self.player, player_b=self.opponent,
            referee=self.referee, court="复测场", scheduled_at=new_time, fixture=self.fixture,
        )
        self.fixture.refresh_from_db()
        self.assertEqual(active_absent_user_ids(self.fixture), set())
        self.assertFalse(Fixture.objects.filter(pk=self.fixture.pk).annotate(
            pending_absence=Exists(active_leave_subquery())
        ).get().pending_absence)
        self.assertTrue(has_approved_leave_conflict([self.player.pk], old_start))
        self.assertFalse(has_approved_leave_conflict([self.player.pk], new_time))
        self.player.role = Role.REFEREE
        self.player.save(update_fields=["role"])
        old = LeaveRequest.objects.get(applicant=self.player)
        self.assertEqual(old.original_role, LeaveRole.PLAYER)
        self.assertEqual(old.original_start, old_start)
        self.assertEqual(old.status, LeaveStatus.APPROVED)
        self.client.force_login(self.player)
        detail = self.client.get(reverse("leave-detail", args=[old.pk]))
        self.assertEqual(detail.json()["original_role"], "player")
        self.assertEqual(detail.json()["fixture_id"], self.fixture.pk)

    def test_stale_workspace_option_cannot_apply_to_changed_time(self):
        self.client.force_login(self.player)
        choice = f"{self.fixture.pk}:{self.fixture.revision}"
        self.assertContains(self.client.get(reverse("leave-workspace")), choice)
        self.fixture.scheduled_at += timedelta(hours=3)
        self.fixture.save(update_fields=["scheduled_at"])
        response = self.client.post(reverse("leave-apply"), {
            "fixture_id": choice, "reason": "课程冲突",
        })
        self.assertContains(response, "场次已更新", status_code=400)
        self.assertEqual(self._counts(), (0, 0, 0, 0))
        response = self.client.post(reverse("leave-apply"), {
            "fixture_id": f"{self.fixture.pk}:{self.fixture.revision}", "reason": "课程冲突",
        })
        self.assertEqual(response.status_code, 302)
        leave = LeaveRequest.objects.get()
        self.assertEqual(leave.original_start, self.fixture.scheduled_at)

    def test_private_details_and_workspace_disable_cache(self):
        leave = self._submit()
        self.client.force_login(self.player)
        for route in (reverse("leave-workspace"), reverse("leave-detail", args=[leave.pk])):
            response = self.client.get(route)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response.headers["Cache-Control"])
        self.client.force_login(self.manager)
        self.assertIn("no-store", self.client.get(reverse("leave-workspace")).headers["Cache-Control"])
        self.client.force_login(self.referee)
        self.assertEqual(self.client.get(reverse("leave-detail", args=[leave.pk])).status_code, 404)

    def test_application_audit_tracks_object_without_reason(self):
        note = "虚构私人事项"
        leave = submit_leave(self.player, self.fixture, note, {}, "192.0.2.8")
        decide_leave(self.manager, leave, "approve", "", {}, "192.0.2.8")
        submit_log = AuditLog.objects.get(action="leave_submit")
        decision = AuditLog.objects.get(action="leave_decide")
        self.assertEqual(submit_log.after_state, f"leave={leave.pk} status=pending")
        self.assertEqual(decision.before_state, f"leave={leave.pk} status=pending")
        self.assertEqual(decision.after_state, f"leave={leave.pk} status=approved")
        for row in (submit_log, decision):
            self.assertNotIn(note, row.before_state + row.after_state)
            self.assertEqual(row.ip, "192.0.2.8")

    def test_assistant_labels_inferred_history_and_preserves_private_data(self):
        from assistant.tools import tool_leave_status
        leave = self._submit()
        LeaveRequest.objects.filter(pk=leave.pk).update(snapshot_inferred=True)
        answer = str(tool_leave_status(self.player))
        self.assertIn("历史原时段、身份待核实", answer)
        self.assertIn("原身份 选手", answer)
        self.assertNotIn(leave.reason, answer)

    def test_reason_length_boundary_and_rejection_leave_no_side_effects(self):
        for invalid in ("   ", "甲" * 501):
            with self.assertRaises(LeaveError):
                submit_leave(self.player, self.fixture, invalid, {}, "127.0.0.1")
            self.assertEqual(self._counts(), (0, 0, 0, 0))
        leave = submit_leave(self.player, self.fixture, "甲" * 500, {}, "127.0.0.1")
        self.assertEqual(len(leave.reason), 500)
        self.assertEqual(self._counts(), (1, 1, 1, 0))

    def test_private_assistant_queries_and_drafts_never_call_online_handler(self):
        from unittest.mock import Mock
        from assistant.models import AIAssistantLog
        handler = Mock(return_value="不应调用")
        approved = self._submit()
        decide_leave(self.manager, approved, "approve", "", {}, "127.0.0.1")
        self.client.force_login(self.player)
        with override_settings(AI_ONLINE_ENABLED=True, AI_PUBLIC_QA_HANDLER=handler):
            response = self.client.post(reverse("assistant-workspace"), {"question": "我的请假批了吗？"})
            self.assertContains(response, "已批准")
            future = timezone.localtime(self.fixture.scheduled_at + timedelta(days=3))
            response = self.client.post(reverse("assistant-workspace"), {
                "question": f"帮我起草{future:%Y年%m月%d日}第 {self.fixture.pk} 场请假文案，虚构隐私标记"
            })
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, "不应调用")
        handler.assert_not_called()
        self.assertEqual(LeaveRequest.objects.count(), 1)
        self.assertFalse(AIAssistantLog.objects.filter(prompt_preview__contains="虚构隐私标记").exists())
        self.assertFalse(AIAssistantLog.objects.filter(response_text__contains="虚构隐私标记").exists())

    def test_legacy_unscheduled_fixture_still_blocks_duplicate(self):
        self.fixture.scheduled_at = None
        self.fixture.save(update_fields=["scheduled_at"])
        self._submit()
        self.client.force_login(self.player)
        self.assertNotContains(self.client.get(reverse("leave-workspace")), f'value="{self.fixture.pk}:')
        resp = self.client.post(reverse("leave-submit"), self.payload)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("已有待审批或已批准的请假申请", resp.json()["error"])


class ConcurrentLeaveTests(TransactionTestCase):
    def setUp(self):
        if connection.vendor == "sqlite" and connection.creation.is_in_memory_db(connection.settings_dict["NAME"]):
            self.skipTest("Use DJANGO_TEST_DB_PATH for concurrent SQLite writers on separate connections")
        self.player, _, _, self.manager, self.fixture = make_data()

    def _parallel_post(self, user, requests):
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(user)
        gate = Barrier(2)

        def post(args):
            client, (url, payload) = args
            try:
                gate.wait(timeout=10)
                return client.post(url, payload).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(post, zip(clients, requests)))

    def test_concurrent_duplicate_submission_has_one_success(self):
        request = (reverse("leave-submit"), {"fixture_id": self.fixture.pk, "reason": "同时提交"})
        self.assertCountEqual(self._parallel_post(self.player, [request, request]), [200, 400])
        self.assertEqual(LeaveRequest.objects.count(), 1)
        self.assertEqual(LeaveNotification.objects.count(), 1)
        self.assertEqual(AuditLog.objects.filter(action="leave_submit").count(), 1)

    def test_concurrent_legacy_approvals_have_one_success(self):
        leaves = [
            LeaveRequest.objects.create(applicant=self.player, fixture=self.fixture, reason="旧重复单")
            for _ in range(2)
        ]
        requests = [(reverse("leave-decide", args=[leave.pk]), {"action": "approve"}) for leave in leaves]
        self.assertCountEqual(self._parallel_post(self.manager, requests), [200, 400])
        self.assertEqual(LeaveRequest.objects.filter(status=LeaveStatus.APPROVED).count(), 1)
        self.assertEqual(LeaveRequest.objects.filter(status=LeaveStatus.PENDING).count(), 1)
        self.assertEqual(LeaveNotification.objects.count(), 1)
        self.assertEqual(AuditLog.objects.filter(action="leave_decide").count(), 1)
