from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from django.db import connections
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditLog
from leave.models import LeaveNotification, LeaveRequest, LeaveStatus
from leave.services import submit_leave
from matches.models import Fixture, Registration, Tournament
from org.models import Role, User, WorkGroup


class OrganizationManagementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.old_group = WorkGroup.objects.create(name="甲组")
        cls.new_group = WorkGroup.objects.create(name="乙组")
        cls.manager = User.objects.create_user("m_old", role=Role.MANAGER, work_group=cls.old_group)
        cls.new_manager = User.objects.create_user("m_new", role=Role.MANAGER, work_group=cls.new_group)
        cls.member = User.objects.create_user("p_move", role=Role.PLAYER, work_group=cls.old_group)
        cls.other = User.objects.create_user("p_other", role=Role.PLAYER, work_group=cls.old_group)
        cls.staff = User.objects.create_user("staff", role=Role.STAFF, work_group=cls.old_group)
        now = timezone.now()
        cls.event = Tournament.objects.create(name="组织测试赛", signup_start=now, signup_end=now, published=True)
        cls.fixture = Fixture.objects.create(
            tournament=cls.event, player_a=cls.member, player_b=cls.other, scheduled_at=now + timedelta(days=1),
            schedule_published=True,
        )

    def setUp(self):
        self.client.force_login(self.manager)

    def member_data(self, member=None, **changes):
        member = member or self.member
        return {
            "username": member.username, "first_name": member.first_name, "work_group": self.new_group.pk,
            "original_group": member.work_group_id or 0, "is_active": "on", **changes,
        }

    def test_group_create_rename_duplicate_and_protected_delete(self):
        create_url = reverse("org-group-create")
        self.assertEqual(self.client.post(create_url, {"name": "  丙组  "}).status_code, 302)
        group = WorkGroup.objects.get(name="丙组")
        rename_url = reverse("org-group-edit", args=[group.pk])
        self.assertEqual(self.client.post(rename_url, {"name": self.old_group.name}).status_code, 400)
        self.assertEqual(self.client.post(rename_url, {"name": "后勤组"}).status_code, 302)
        self.assertContains(self.client.get(reverse("org-workspace")), "后勤组")
        occupied = reverse("org-group-delete", args=[self.old_group.pk])
        self.assertEqual(self.client.post(occupied).status_code, 400)
        empty = reverse("org-group-delete", args=[group.pk])
        self.assertEqual(self.client.get(empty).status_code, 200)
        self.assertTrue(WorkGroup.objects.filter(pk=group.pk).exists())
        self.assertEqual(self.client.post(empty).status_code, 302)
        self.assertFalse(WorkGroup.objects.filter(pk=group.pk).exists())

    def test_personnel_creation_validates_username_single_group_and_password(self):
        url = reverse("org-member-create")
        valid = {"username": "NewPlayer", "first_name": "新人", "role": "player", "work_group": self.old_group.pk,
                 "password": "TennisQA1234", "password_confirm": "TennisQA1234"}
        invalid = (
            {"username": self.member.username.upper()}, {"work_group": ""}, {"work_group": 999999},
            {"work_group": [self.old_group.pk, self.new_group.pk]}, {"role": "unknown"},
            {"password": "abcdefghi", "password_confirm": "abcdefghi"}, {"password_confirm": "Different123"},
        )
        for changes in invalid:
            with self.subTest(changes=changes):
                response = self.client.post(url, {**valid, **changes})
                self.assertEqual(response.status_code, 400)
                self.assertNotContains(response, valid["password"], status_code=400)
        self.assertFalse(User.objects.filter(username=valid["username"]).exists())
        self.assertEqual(self.client.post(url, valid).status_code, 302)
        created = User.objects.get(username=valid["username"])
        self.assertEqual(created.work_group, self.old_group)
        self.assertEqual(created.role, Role.PLAYER)
        self.assertTrue(created.check_password(valid["password"]))
        self.assertNotEqual(created.password, valid["password"])
        self.assertFalse(AuditLog.objects.filter(after_state__contains=valid["password"]).exists())

    def test_manager_only_and_csrf_on_writes(self):
        home = reverse("org-workspace")
        self.assertContains(self.client.get(reverse("home")), f'href="{home}"')
        settings = [
            ("org-group-create", []), ("org-group-edit", [self.old_group.pk]),
            ("org-group-delete", [self.new_group.pk]), ("org-member-create", []),
            ("org-member-edit", [self.member.pk]), ("org-member-delete", [self.member.pk]),
            ("org-member-role", [self.member.pk]),
        ]
        staff_client = Client()
        staff_client.force_login(self.staff)
        self.assertNotContains(staff_client.get(reverse("home")), f'href="{home}"')
        self.assertEqual(staff_client.get(home).status_code, 403)
        self.assertEqual(Client().get(home).status_code, 302)
        manager_csrf = Client(enforce_csrf_checks=True)
        manager_csrf.force_login(self.manager)
        for route, args in settings:
            url = reverse(route, args=args)
            with self.subTest(route=route):
                self.assertEqual(staff_client.get(url).status_code, 403)
                self.assertEqual(staff_client.post(url).status_code, 403)
                self.assertEqual(manager_csrf.post(url).status_code, 403)
        page = manager_csrf.get(reverse("org-group-create"))
        self.assertIn("no-store", page.headers["Cache-Control"])
        correct = manager_csrf.cookies["csrftoken"].value
        self.assertEqual(manager_csrf.post(page.request["PATH_INFO"], {"name": "新组", "csrfmiddlewaretoken": correct}).status_code, 302)

    def test_member_delete_preserves_business_records_and_rejects_self(self):
        created = User.objects.create_user("idle", work_group=self.old_group)
        Registration.objects.create(tournament=self.event, player=self.other)
        for target in (self.manager, self.other, self.member):
            with self.subTest(target=target.username):
                url = reverse("org-member-delete", args=[target.pk])
                self.assertEqual(self.client.post(url).status_code, 400)
                self.assertTrue(User.objects.filter(pk=target.pk).exists())
        delete = reverse("org-member-delete", args=[created.pk])
        self.assertEqual(self.client.get(delete).status_code, 200)
        self.assertTrue(User.objects.filter(pk=created.pk).exists())
        self.assertEqual(self.client.post(delete).status_code, 302)
        self.assertFalse(User.objects.filter(pk=created.pk).exists())

    def test_deactivation_blocks_login_existing_session_and_retains_records(self):
        self.member.set_password("TennisQA1234")
        self.member.save(update_fields=["password"])
        session = Client()
        session.force_login(self.member)
        self.assertEqual(self.client.post(reverse("org-member-edit", args=[self.manager.pk]),
                                          self.member_data(self.manager, is_active="")).status_code, 400)
        registration = Registration.objects.create(tournament=self.event, player=self.member)
        url = reverse("org-member-edit", args=[self.member.pk])
        self.assertEqual(self.client.post(url, self.member_data(is_active="", work_group=self.old_group.pk)).status_code, 302)
        self.assertEqual(session.get(reverse("leave-workspace")).status_code, 302)
        self.assertFalse(Client().login(username=self.member.username, password="TennisQA1234"))
        self.assertTrue(Registration.objects.filter(pk=registration.pk).exists())
        self.member.refresh_from_db()
        self.assertFalse(self.member.is_active)

    def test_role_management_reuses_existing_checks_and_audit(self):
        self_url = reverse("org-member-role", args=[self.manager.pk])
        self.assertEqual(self.client.post(self_url, {"new_role": Role.PLAYER, "original_role": Role.MANAGER}).status_code, 400)
        url = reverse("org-member-role", args=[self.other.pk])
        self.assertEqual(self.client.post(url, {"new_role": Role.REFEREE, "original_role": Role.PLAYER}).status_code, 302)
        self.assertEqual(self.client.post(url, {"new_role": Role.STAFF, "original_role": Role.PLAYER}).status_code, 400)
        self.other.refresh_from_db()
        self.assertEqual(self.other.role, Role.REFEREE)
        self.assertTrue(AuditLog.objects.filter(actor=self.manager, action="role_change").exists())

    def test_transfer_routes_only_pending_leave_and_notifies_new_group(self):
        active_second = User.objects.create_user("m_new_second", role=Role.MANAGER, work_group=self.new_group)
        inactive = User.objects.create_user("m_new_off", role=Role.MANAGER, work_group=self.new_group, is_active=False)
        pending = submit_leave(self.member, self.fixture, "仅本人和新组可见", {}, "127.0.0.1")
        next_fixture = Fixture.objects.create(
            tournament=self.event, player_a=self.member, player_b=self.other,
            scheduled_at=self.fixture.scheduled_at + timedelta(days=1), schedule_published=True,
        )
        another_pending = submit_leave(self.member, next_fixture, "第二张待审批", {}, "127.0.0.1")
        completed = LeaveRequest.objects.create(applicant=self.member, fixture=self.fixture, status=LeaveStatus.REJECTED, reason="已结单")
        detail = reverse("leave-detail", args=[pending.pk])
        decide = reverse("leave-decide", args=[pending.pk])
        workspace = reverse("leave-workspace")
        self.assertEqual(self.client.get(detail).status_code, 200)
        new_client = Client()
        new_client.force_login(self.new_manager)
        self.assertEqual(new_client.get(detail).status_code, 404)
        edit = reverse("org-member-edit", args=[self.member.pk])
        transfer = self.member_data(first_name="新姓名")
        self.assertEqual(self.client.post(edit, transfer).status_code, 302)
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertEqual(self.client.post(decide, {"action": "approve"}).status_code, 404)
        self.assertNotContains(self.client.get(workspace), "仅本人和新组可见")
        self.assertEqual(new_client.get(detail).status_code, 200)
        self.assertContains(new_client.get(workspace), "转组待审批请假")
        notices = LeaveNotification.objects.filter(leave_request=pending, event="transferred")
        self.assertEqual(set(notices.values_list("recipient_id", flat=True)), {self.new_manager.pk, active_second.pk})
        self.assertEqual(LeaveNotification.objects.filter(leave_request=another_pending, event="transferred").count(), 2)
        self.assertFalse(notices.filter(recipient=inactive).exists())
        self.assertFalse(LeaveNotification.objects.filter(leave_request=completed, event="transferred").exists())
        self.assertEqual(self.client.post(edit, transfer).status_code, 400)
        self.member.refresh_from_db()
        self.assertEqual(self.member.first_name, "新姓名")
        self.assertEqual(self.client.post(edit, self.member_data()).status_code, 302)
        self.assertEqual(notices.count(), 2)
        self.assertEqual(new_client.post(decide, {"action": "approve"}).status_code, 200)
        pending.refresh_from_db()
        completed.refresh_from_db()
        self.assertEqual(pending.status, LeaveStatus.APPROVED)
        self.assertEqual(completed.status, LeaveStatus.REJECTED)

    def test_transfer_without_active_manager_or_on_notice_failure_rolls_back(self):
        pending = submit_leave(self.member, self.fixture, "待审批", {}, "127.0.0.1")
        no_manager = WorkGroup.objects.create(name="无人值班组")
        User.objects.create_user("off_mgr", work_group=no_manager, role=Role.MANAGER, is_active=False)
        edit = reverse("org-member-edit", args=[self.member.pk])
        response = self.client.post(edit, self.member_data(work_group=no_manager.pk))
        self.assertContains(response, "先为目标组安排启用的管理人员", status_code=400)
        User.objects.filter(pk=self.member.pk).update(role=Role.MANAGER)
        response = self.client.post(edit, self.member_data(work_group=no_manager.pk))
        self.assertContains(response, "先为目标组安排启用的管理人员", status_code=400)
        with patch("leave.services.LeaveNotification.objects.bulk_create", side_effect=RuntimeError("synthetic failure")):
            with self.assertRaises(RuntimeError):
                self.client.post(edit, self.member_data(first_name="应回滚"))
        self.member.refresh_from_db()
        self.assertEqual(self.member.work_group, self.old_group)
        self.assertEqual(self.member.first_name, "")
        self.assertFalse(AuditLog.objects.filter(action="org_member_transfer").exists())
        self.assertEqual(LeaveNotification.objects.filter(leave_request=pending).count(), 1)

    def test_legacy_ungrouped_member_can_receive_a_group(self):
        legacy = User.objects.create_user("legacy_member", role=Role.PLAYER)
        edit = reverse("org-member-edit", args=[legacy.pk])
        self.assertEqual(self.client.post(edit, self.member_data(legacy)).status_code, 302)
        legacy.refresh_from_db()
        self.assertEqual(legacy.work_group, self.new_group)
        self.assertTrue(AuditLog.objects.filter(action="org_member_transfer", actor=self.manager).exists())

    def test_promoted_applicant_requires_another_manager_to_review(self):
        leave = submit_leave(self.member, self.fixture, "本人申请", {}, "127.0.0.1")
        role = reverse("org-member-role", args=[self.member.pk])
        self.assertEqual(self.client.post(role, {"new_role": Role.MANAGER, "original_role": Role.PLAYER}).status_code, 302)
        self.assertEqual(self.client.post(reverse("org-member-edit", args=[self.member.pk]), self.member_data()).status_code, 302)
        self.assertFalse(LeaveNotification.objects.filter(leave_request=leave, recipient=self.member, event="transferred").exists())
        applicant_client = Client()
        applicant_client.force_login(self.member)
        page = applicant_client.get(reverse("leave-workspace"))
        self.assertEqual(list(page.context["pending"]), [])
        self.assertEqual(list(page.context["my_leaves"]), [leave])
        decide = reverse("leave-decide", args=[leave.pk])
        for action in ("approve", "reject"):
            response = applicant_client.post(decide, {"action": action, "reject_reason": "虚构测试理由"})
            self.assertEqual(response.status_code, 400)
            self.assertIn("本人申请须由其他同组管理人员审批", response.json()["error"])
        self.assertFalse(AuditLog.objects.filter(actor=self.member, action="leave_decide").exists())
        colleague = Client()
        colleague.force_login(self.new_manager)
        self.assertEqual(colleague.post(decide, {"action": "approve"}).status_code, 200)


class ConcurrentTransferTests(TransactionTestCase):
    def test_transfer_and_old_group_approval_have_consistent_outcomes(self):
        old_group = WorkGroup.objects.create(name="并发旧组")
        new_group = WorkGroup.objects.create(name="并发新组")
        old_manager = User.objects.create_user("old_mgr", role=Role.MANAGER, work_group=old_group)
        new_manager = User.objects.create_user("new_mgr", role=Role.MANAGER, work_group=new_group)
        member = User.objects.create_user("transfer_player", role=Role.PLAYER, work_group=old_group)
        opponent = User.objects.create_user("other_player", role=Role.PLAYER, work_group=old_group)
        now = timezone.now()
        event = Tournament.objects.create(name="并发验收赛", published=True, signup_start=now, signup_end=now)
        fixture = Fixture.objects.create(
            tournament=event, player_a=member, player_b=opponent,
            scheduled_at=now + timedelta(days=1), schedule_published=True,
        )
        leave = submit_leave(member, fixture, "合成并发申请", {}, "127.0.0.1")
        transfer_client, approval_client = Client(), Client()
        transfer_client.force_login(new_manager)
        approval_client.force_login(old_manager)
        edit = reverse("org-member-edit", args=[member.pk])
        decide = reverse("leave-decide", args=[leave.pk])
        operations = (
            (transfer_client, edit, {"username": member.username, "work_group": new_group.pk,
                                    "original_group": old_group.pk, "is_active": "on"}),
            (approval_client, decide, {"action": "approve"}),
        )
        ready = Barrier(2)

        def post(operation):
            client, url, payload = operation
            try:
                ready.wait(timeout=10)
                return client.post(url, payload).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            transfer_status, approval_status = pool.map(post, operations)
        self.assertEqual(transfer_status, 302)
        self.assertIn(approval_status, (200, 400, 404))
        member.refresh_from_db()
        leave.refresh_from_db()
        self.assertEqual(member.work_group, new_group)
        self.assertEqual(approval_client.get(reverse("leave-detail", args=[leave.pk])).status_code, 404)
        transferred = LeaveNotification.objects.filter(leave_request=leave, event="transferred")
        if approval_status == 200:
            self.assertEqual(leave.status, LeaveStatus.APPROVED)
            self.assertFalse(transferred.exists())
        else:
            self.assertEqual(leave.status, LeaveStatus.PENDING)
            self.assertEqual(list(transferred.values_list("recipient_id", flat=True)), [new_manager.pk])
