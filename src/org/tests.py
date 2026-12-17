"""角色校验、组织与人员档案维护测试。主责：曾子恒。"""
from django.core.exceptions import PermissionDenied
from django.test import Client, TestCase
from django.urls import reverse

from audit.models import AuditLog
from audit.services import record
from notice.models import Announcement, AnnouncementStatus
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


class OrgManagementTests(TestCase):
    def setUp(self):
        self.group_a = WorkGroup.objects.create(name="竞赛一组")
        self.group_b = WorkGroup.objects.create(name="竞赛二组")
        self.manager = User.objects.create_user(
            "org_manager", password="Password1", role=Role.MANAGER, work_group=self.group_a,
        )
        self.staff = User.objects.create_user(
            "org_staff", password="Password1", role=Role.STAFF, work_group=self.group_a,
        )
        self.referee = User.objects.create_user(
            "org_referee", password="Password1", role=Role.REFEREE, work_group=self.group_a,
        )
        self.player = User.objects.create_user(
            "org_player", password="Password1", role=Role.PLAYER, work_group=self.group_a,
        )

    def test_anonymous_redirects_to_login(self):
        url = reverse("org-workspace")
        self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}")
        self.assertRedirects(
            self.client.post(reverse("org-group-create"), {"name": "新组"}),
            f"{reverse('login')}?next={reverse('org-group-create')}",
        )

    def test_non_manager_forbidden_and_nav_hides_org_link(self):
        org_url = reverse("org-workspace")
        for user in (self.staff, self.referee, self.player):
            with self.subTest(role=user.role):
                self.client.force_login(user)
                home = self.client.get(reverse("home"))
                self.assertNotContains(home, f'href="{org_url}"')
                self.assertEqual(self.client.get(org_url).status_code, 403)
                self.assertEqual(
                    self.client.post(
                        reverse("org-group-create"),
                        {"name": "越权组", "role": Role.MANAGER},
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.post(
                        reverse("org-group-edit", args=[self.group_a.pk]),
                        {"name": "篡改组名", "role": Role.MANAGER},
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.post(
                        reverse("org-group-delete", args=[self.group_b.pk]),
                        {"role": Role.MANAGER},
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.post(
                        reverse("org-member-create"),
                        {
                            "username": "forged_user",
                            "work_group": self.group_a.pk,
                            "role": Role.MANAGER,
                            "password": "Password1",
                        },
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.post(
                        reverse("org-member-edit", args=[self.player.pk]),
                        {
                            "username": self.player.username,
                            "work_group": self.group_b.pk,
                            "role": Role.MANAGER,
                        },
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.post(
                        reverse("org-member-delete", args=[self.player.pk]),
                        {"role": Role.MANAGER},
                    ).status_code,
                    403,
                )

        self.client.force_login(self.manager)
        self.assertContains(self.client.get(reverse("home")), f'href="{org_url}"')
        ws = self.client.get(org_url)
        self.assertEqual(ws.status_code, 200)
        self.assertIn("no-store", ws.headers["Cache-Control"])

    def test_workgroup_crud_and_nonempty_delete_blocked(self):
        self.client.force_login(self.manager)
        created = self.client.post(reverse("org-group-create"), {"name": "裁判保障组"})
        self.assertRedirects(created, reverse("org-workspace"))
        new_group = WorkGroup.objects.get(name="裁判保障组")
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.manager,
                action="workgroup_create",
                after_state=f"group={new_group.pk}:裁判保障组",
            ).exists()
        )

        # Duplicate / empty / too-long rejected with 400
        self.assertEqual(
            self.client.post(reverse("org-group-create"), {"name": "裁判保障组"}).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(reverse("org-group-create"), {"name": "   "}).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(reverse("org-group-create"), {"name": "组" * 41}).status_code,
            400,
        )

        # Rename
        renamed = self.client.post(
            reverse("org-group-edit", args=[new_group.pk]),
            {"name": "裁判调度组"},
        )
        self.assertRedirects(renamed, reverse("org-workspace"))
        new_group.refresh_from_db()
        self.assertEqual(new_group.name, "裁判调度组")
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.manager,
                action="workgroup_update",
                before_state="裁判保障组",
                after_state="裁判调度组",
            ).exists()
        )

        # Delete empty group succeeds
        deleted = self.client.post(reverse("org-group-delete", args=[new_group.pk]))
        self.assertRedirects(deleted, reverse("org-workspace"))
        self.assertFalse(WorkGroup.objects.filter(pk=new_group.pk).exists())
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.manager,
                action="workgroup_delete",
                before_state=f"group={new_group.pk}:裁判调度组",
            ).exists()
        )

        # UC-03 1b: Delete non-empty group returns 400 and keeps group + members intact
        blocked = self.client.post(reverse("org-group-delete", args=[self.group_a.pk]))
        self.assertEqual(blocked.status_code, 400)
        self.assertContains(blocked, "该工作组仍有所属人员，无法删除", status_code=400)
        self.assertTrue(WorkGroup.objects.filter(pk=self.group_a.pk).exists())
        self.assertEqual(self.group_a.members.count(), 4)

    def test_create_member_password_rules_and_single_group_constraint(self):
        self.client.force_login(self.manager)
        create_url = reverse("org-member-create")

        # Valid create
        resp = self.client.post(
            create_url,
            {
                "username": "new_player1",
                "work_group": self.group_b.pk,
                "role": Role.PLAYER,
                "password": "InitPass99",
            },
        )
        self.assertRedirects(resp, reverse("org-workspace"))
        created = User.objects.get(username="new_player1")
        self.assertEqual(created.work_group_id, self.group_b.pk)
        self.assertEqual(created.role, Role.PLAYER)
        self.assertTrue(created.password.startswith("pbkdf2_sha256$"))
        self.assertTrue(created.check_password("InitPass99"))
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.manager,
                action="member_create",
                after_state="user=new_player1 role=player group=竞赛二组",
            ).exists()
        )

        # Duplicate username -> 400
        dup = self.client.post(
            create_url,
            {
                "username": "new_player1",
                "work_group": self.group_b.pk,
                "role": Role.PLAYER,
                "password": "InitPass99",
            },
        )
        self.assertEqual(dup.status_code, 400)
        self.assertNotContains(dup, "InitPass99", status_code=400)

        # Weak passwords -> 400 and never echo password
        for idx, weak in enumerate(("short1", "12345678", "abcdefgh"), start=1):
            bad = self.client.post(
                create_url,
                {
                    "username": f"weak_user_{idx}",
                    "work_group": self.group_b.pk,
                    "role": Role.PLAYER,
                    "password": weak,
                },
            )
            self.assertEqual(bad.status_code, 400)
            self.assertNotContains(bad, weak, status_code=400)

        # UC-03 2a: Multiple work_group values or empty work_group -> 400
        multi = self.client.post(
            create_url,
            {
                "username": "multi_group_user",
                "work_group": [self.group_a.pk, self.group_b.pk],
                "role": Role.PLAYER,
                "password": "InitPass99",
            },
        )
        self.assertEqual(multi.status_code, 400)
        self.assertContains(multi, "每名人员只能归属一个工作组", status_code=400)
        self.assertFalse(User.objects.filter(username="multi_group_user").exists())

        empty_group = self.client.post(
            create_url,
            {
                "username": "no_group_user",
                "work_group": "",
                "role": Role.PLAYER,
                "password": "InitPass99",
            },
        )
        self.assertEqual(empty_group.status_code, 400)
        self.assertFalse(User.objects.filter(username="no_group_user").exists())

    def test_edit_member_syncs_role_change_audit_and_blocks_self_downgrade(self):
        self.client.force_login(self.manager)
        edit_url = reverse("org-member-edit", args=[self.player.pk])

        # Multi-group parameter rejected on edit too
        multi = self.client.post(
            edit_url,
            {
                "username": self.player.username,
                "work_group": [self.group_a.pk, self.group_b.pk],
                "role": Role.REFEREE,
            },
        )
        self.assertEqual(multi.status_code, 400)
        self.player.refresh_from_db()
        self.assertEqual(self.player.role, Role.PLAYER)

        # Valid edit changes group and role -> writes both member_update and role_change audits
        ok = self.client.post(
            edit_url,
            {
                "username": "org_player_renamed",
                "work_group": self.group_b.pk,
                "role": Role.REFEREE,
            },
        )
        self.assertRedirects(ok, reverse("org-workspace"))
        self.player.refresh_from_db()
        self.assertEqual(self.player.username, "org_player_renamed")
        self.assertEqual(self.player.work_group_id, self.group_b.pk)
        self.assertEqual(self.player.role, Role.REFEREE)
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.manager,
                action="member_update",
                before_state="user=org_player role=player group=竞赛一组",
                after_state="user=org_player_renamed role=referee group=竞赛二组",
            ).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.manager,
                action="role_change",
                before_state=Role.PLAYER,
                after_state=Role.REFEREE,
            ).exists()
        )

        # Manager cannot demote self
        demote = self.client.post(
            reverse("org-member-edit", args=[self.manager.pk]),
            {
                "username": self.manager.username,
                "work_group": self.group_a.pk,
                "role": Role.STAFF,
            },
        )
        self.assertEqual(demote.status_code, 400)
        self.assertContains(demote, "不能降级当前登录的管理人员账号", status_code=400)
        self.manager.refresh_from_db()
        self.assertEqual(self.manager.role, Role.MANAGER)

    def test_delete_member_handles_unreferenced_self_and_protected_records(self):
        self.client.force_login(self.manager)

        # 1. Delete fresh member without references -> 302 + member_delete audit
        fresh = User.objects.create_user(
            "temp_member", password="Password1", role=Role.PLAYER, work_group=self.group_b,
        )
        ok = self.client.post(reverse("org-member-delete", args=[fresh.pk]))
        self.assertRedirects(ok, reverse("org-workspace"))
        self.assertFalse(User.objects.filter(pk=fresh.pk).exists())
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.manager,
                action="member_delete",
                before_state="user=temp_member role=player group=竞赛二组",
            ).exists()
        )

        # 2. Delete self -> 400
        self_del = self.client.post(reverse("org-member-delete", args=[self.manager.pk]))
        self.assertEqual(self_del.status_code, 400)
        self.assertContains(self_del, "不能删除当前登录的管理人员账号", status_code=400)
        self.assertTrue(User.objects.filter(pk=self.manager.pk).exists())

        # 3. Delete member referenced by AuditLog (PROTECT) -> 400 (never 500)
        record(actor=self.player, action="login_success", ip="127.0.0.1")
        protected_audit = self.client.post(reverse("org-member-delete", args=[self.player.pk]))
        self.assertEqual(protected_audit.status_code, 400)
        self.assertContains(protected_audit, "禁止删除", status_code=400)
        self.assertTrue(User.objects.filter(pk=self.player.pk).exists())

        # 4. Delete member referenced by Announcement (PROTECT) -> 400 (never 500)
        Announcement.objects.create(
            title="关联公告",
            body="正文",
            status=AnnouncementStatus.PUBLISHED,
            author=self.staff,
        )
        protected_notice = self.client.post(reverse("org-member-delete", args=[self.staff.pk]))
        self.assertEqual(protected_notice.status_code, 400)
        self.assertTrue(User.objects.filter(pk=self.staff.pk).exists())

    def test_assign_role_supports_json_and_org_form_modes(self):
        self.client.force_login(self.manager)
        role_url = reverse("assign-role", args=[self.player.pk])

        # JSON mode: 200
        json_ok = self.client.post(role_url, {"new_role": Role.STAFF})
        self.assertEqual(json_ok.status_code, 200)
        self.assertEqual(json_ok.json(), {"id": self.player.id, "role": Role.STAFF})

        # JSON mode: 400 invalid role
        json_bad = self.client.post(role_url, {"new_role": "superadmin"})
        self.assertEqual(json_bad.status_code, 400)

        # JSON mode: 400 self downgrade
        json_self = self.client.post(
            reverse("assign-role", args=[self.manager.pk]),
            {"new_role": Role.PLAYER},
        )
        self.assertEqual(json_self.status_code, 400)

        # JSON mode: 404 nonexistent user
        json_404 = self.client.post(reverse("assign-role", args=[999999]), {"new_role": Role.PLAYER})
        self.assertEqual(json_404.status_code, 404)

        # Form mode (return_to=org): 302 redirect on success
        form_ok = self.client.post(role_url, {"new_role": Role.REFEREE, "return_to": "org"})
        self.assertRedirects(form_ok, reverse("org-workspace"))
        self.player.refresh_from_db()
        self.assertEqual(self.player.role, Role.REFEREE)

        # Form mode (return_to=org): 400 on invalid role
        form_bad = self.client.post(role_url, {"new_role": "invalid", "return_to": "org"})
        self.assertEqual(form_bad.status_code, 400)

    def test_workspace_filters_by_group_and_role(self):
        other = User.objects.create_user(
            "group_b_ref", password="Password1", role=Role.REFEREE, work_group=self.group_b,
        )
        self.client.force_login(self.manager)
        filtered = self.client.get(
            reverse("org-workspace"),
            {"group": str(self.group_b.pk), "role": Role.REFEREE},
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertContains(filtered, other.username)
        self.assertNotContains(filtered, self.player.username)

    def test_missing_csrf_token_rejected_on_org_writes(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.manager)
        self.assertEqual(
            csrf_client.post(reverse("org-group-create"), {"name": "无令牌组"}).status_code,
            403,
        )
        self.assertEqual(
            csrf_client.post(
                reverse("assign-role", args=[self.player.pk]),
                {"new_role": Role.STAFF},
            ).status_code,
            403,
        )

