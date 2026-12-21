"""赛事公告发布、编辑、撤回、可见性与 XSS/CSP 回归测试。主责：周启泰。"""
from django.test import Client, TestCase
from django.urls import reverse

from audit.models import AuditLog
from notice.models import Announcement, AnnouncementStatus
from org.models import Role, User, WorkGroup


class AnnouncementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.group = WorkGroup.objects.create(name="公告测试组")
        cls.manager = User.objects.create_user(
            "notice_manager", password="Password1", role=Role.MANAGER, work_group=cls.group,
        )
        cls.staff = User.objects.create_user(
            "notice_staff", password="Password1", role=Role.STAFF, work_group=cls.group,
        )
        cls.referee = User.objects.create_user(
            "notice_referee", password="Password1", role=Role.REFEREE, work_group=cls.group,
        )
        cls.player = User.objects.create_user(
            "notice_player", password="Password1", role=Role.PLAYER, work_group=cls.group,
        )

    def test_anonymous_cannot_access_announcements_or_see_on_home(self):
        ann = Announcement.objects.create(
            title="公开测试公告",
            body="仅登录后可见正文",
            status=AnnouncementStatus.PUBLISHED,
            author=self.staff,
        )
        list_url = reverse("notice-list")
        detail_url = reverse("notice-detail", args=[ann.pk])
        create_url = reverse("notice-create")

        self.assertRedirects(self.client.get(list_url), f"{reverse('login')}?next={list_url}")
        self.assertRedirects(self.client.get(detail_url), f"{reverse('login')}?next={detail_url}")
        self.assertRedirects(self.client.get(create_url), f"{reverse('login')}?next={create_url}")

        home_resp = self.client.get(reverse("home"))
        self.assertEqual(home_resp.status_code, 200)
        self.assertNotContains(home_resp, "公开测试公告")
        self.assertNotContains(home_resp, "仅登录后可见正文")

    def test_staff_and_manager_lifecycle_with_audit(self):
        for actor in (self.staff, self.manager):
            with self.subTest(role=actor.role):
                self.client.force_login(actor)
                created = self.client.post(
                    reverse("notice-create"),
                    {"title": f"{actor.role}首条公告", "body": "第一行\n第二行"},
                )
                ann = Announcement.objects.get(title=f"{actor.role}首条公告")
                self.assertRedirects(created, reverse("notice-detail", args=[ann.pk]))
                self.assertEqual(ann.status, AnnouncementStatus.PUBLISHED)
                pub_log = AuditLog.objects.filter(
                    actor=actor, action="announcement_publish",
                ).order_by("-pk").first()
                self.assertIsNotNone(pub_log)
                self.assertEqual(pub_log.before_state, "withdrawn")
                self.assertEqual(pub_log.after_state, f"announcement={ann.pk} published")
                self.assertEqual(pub_log.ip, "127.0.0.1")

                edited = self.client.post(
                    reverse("notice-edit", args=[ann.pk]),
                    {"title": f"{actor.role}更新标题", "body": "更新后正文"},
                )
                self.assertRedirects(edited, reverse("notice-detail", args=[ann.pk]))
                ann.refresh_from_db()
                self.assertEqual(ann.title, f"{actor.role}更新标题")
                self.assertEqual(ann.status, AnnouncementStatus.PUBLISHED)
                edit_log = AuditLog.objects.filter(
                    actor=actor, action="announcement_edit",
                ).order_by("-pk").first()
                self.assertEqual(edit_log.before_state, f"announcement={ann.pk} published")
                self.assertEqual(edit_log.after_state, f"announcement={ann.pk} published")

                withdrawn = self.client.post(reverse("notice-withdraw", args=[ann.pk]))
                self.assertRedirects(withdrawn, reverse("notice-detail", args=[ann.pk]))
                ann.refresh_from_db()
                self.assertEqual(ann.status, AnnouncementStatus.WITHDRAWN)
                wd_log = AuditLog.objects.filter(
                    actor=actor, action="announcement_withdraw",
                ).order_by("-pk").first()
                self.assertEqual(wd_log.before_state, "published")
                self.assertEqual(wd_log.after_state, f"announcement={ann.pk} withdrawn")

                republished = self.client.post(reverse("notice-publish", args=[ann.pk]))
                self.assertRedirects(republished, reverse("notice-detail", args=[ann.pk]))
                ann.refresh_from_db()
                self.assertEqual(ann.status, AnnouncementStatus.PUBLISHED)

    def test_player_and_referee_cannot_manage_announcements_even_with_forged_role(self):
        ann = Announcement.objects.create(
            title="原始公告",
            body="原始内容",
            status=AnnouncementStatus.PUBLISHED,
            author=self.staff,
        )
        for user in (self.player, self.referee):
            with self.subTest(role=user.role):
                self.client.force_login(user)
                self.assertEqual(self.client.get(reverse("notice-create")).status_code, 403)
                self.assertEqual(
                    self.client.post(
                        reverse("notice-create"),
                        {"title": "越权公告", "body": "内容", "role": Role.STAFF},
                    ).status_code,
                    403,
                )
                self.assertEqual(self.client.get(reverse("notice-edit", args=[ann.pk])).status_code, 403)
                self.assertEqual(
                    self.client.post(
                        reverse("notice-edit", args=[ann.pk]),
                        {"title": "篡改", "body": "篡改", "role": Role.MANAGER},
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.post(
                        reverse("notice-withdraw", args=[ann.pk]),
                        {"role": Role.STAFF},
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.post(
                        reverse("notice-publish", args=[ann.pk]),
                        {"role": Role.MANAGER},
                    ).status_code,
                    403,
                )
        ann.refresh_from_db()
        self.assertEqual(ann.title, "原始公告")
        self.assertEqual(ann.status, AnnouncementStatus.PUBLISHED)
        self.assertEqual(Announcement.objects.count(), 1)

    def test_withdrawn_announcement_hidden_from_non_staff_and_visible_after_republish(self):
        ann = Announcement.objects.create(
            title="赛程临时调整通知",
            body="请留意下午场地安排",
            status=AnnouncementStatus.PUBLISHED,
            author=self.staff,
        )
        self.client.force_login(self.staff)
        self.client.post(reverse("notice-withdraw", args=[ann.pk]))

        for viewer in (self.player, self.referee):
            with self.subTest(viewer=viewer.role):
                self.client.force_login(viewer)
                list_resp = self.client.get(reverse("notice-list") + "?status=withdrawn")
                self.assertEqual(list_resp.status_code, 200)
                self.assertNotContains(list_resp, "赛程临时调整通知")
                home_resp = self.client.get(reverse("home"))
                self.assertNotContains(home_resp, "赛程临时调整通知")
                detail_resp = self.client.get(reverse("notice-detail", args=[ann.pk]))
                self.assertEqual(detail_resp.status_code, 404)

        self.client.force_login(self.staff)
        staff_list = self.client.get(reverse("notice-list") + "?status=withdrawn")
        self.assertContains(staff_list, "赛程临时调整通知")
        self.assertEqual(self.client.get(reverse("notice-detail", args=[ann.pk])).status_code, 200)
        self.client.post(reverse("notice-publish", args=[ann.pk]))

        self.client.force_login(self.player)
        self.assertContains(self.client.get(reverse("notice-list")), "赛程临时调整通知")
        self.assertContains(self.client.get(reverse("home")), "赛程临时调整通知")
        self.assertContains(self.client.get(reverse("notice-detail", args=[ann.pk])), "请留意下午场地安排")

    def test_direct_status_parameter_rejected_and_edit_preserves_withdrawn_status(self):
        ann = Announcement.objects.create(
            title="待测公告",
            body="原始正文",
            status=AnnouncementStatus.PUBLISHED,
            author=self.staff,
        )
        self.client.force_login(self.staff)

        create_bad = self.client.post(
            reverse("notice-create"),
            {"title": "注入状态", "body": "测试", "status": AnnouncementStatus.WITHDRAWN},
        )
        self.assertEqual(create_bad.status_code, 400)
        self.assertContains(create_bad, "请求不得携带目标状态", status_code=400)
        self.assertEqual(Announcement.objects.count(), 1)

        edit_bad = self.client.post(
            reverse("notice-edit", args=[ann.pk]),
            {"title": "篡改标题", "body": "篡改正文", "status": AnnouncementStatus.WITHDRAWN},
        )
        self.assertEqual(edit_bad.status_code, 400)
        self.assertContains(edit_bad, "请求不得携带目标状态", status_code=400)
        ann.refresh_from_db()
        self.assertEqual(ann.title, "待测公告")

        withdraw_bad = self.client.post(
            reverse("notice-withdraw", args=[ann.pk]),
            {"status": AnnouncementStatus.WITHDRAWN},
        )
        self.assertEqual(withdraw_bad.status_code, 400)
        ann.refresh_from_db()
        self.assertEqual(ann.status, AnnouncementStatus.PUBLISHED)

        # Withdraw legitimately, then verify edit keeps status=withdrawn
        self.client.post(reverse("notice-withdraw", args=[ann.pk]))
        ann.refresh_from_db()
        self.assertEqual(ann.status, AnnouncementStatus.WITHDRAWN)

        publish_bad = self.client.post(
            reverse("notice-publish", args=[ann.pk]),
            {"status": AnnouncementStatus.PUBLISHED},
        )
        self.assertEqual(publish_bad.status_code, 400)
        ann.refresh_from_db()
        self.assertEqual(ann.status, AnnouncementStatus.WITHDRAWN)

        edited = self.client.post(
            reverse("notice-edit", args=[ann.pk]),
            {"title": "草稿修改", "body": "仅修订文案"},
        )
        self.assertRedirects(edited, reverse("notice-detail", args=[ann.pk]))
        ann.refresh_from_db()
        self.assertEqual(ann.title, "草稿修改")
        self.assertEqual(ann.status, AnnouncementStatus.WITHDRAWN)

    def test_invalid_state_transitions_return_400(self):
        ann = Announcement.objects.create(
            title="状态检查",
            body="正文",
            status=AnnouncementStatus.PUBLISHED,
            author=self.staff,
        )
        self.client.force_login(self.staff)
        already_pub = self.client.post(reverse("notice-publish", args=[ann.pk]))
        self.assertEqual(already_pub.status_code, 400)

        self.client.post(reverse("notice-withdraw", args=[ann.pk]))
        already_wd = self.client.post(reverse("notice-withdraw", args=[ann.pk]))
        self.assertEqual(already_wd.status_code, 400)

    def test_xss_payload_is_escaped_and_csp_header_present(self):
        xss_title = "<script>alert('xss')</script>标题"
        xss_body = "<script>alert('xss')</script><img src=x onerror=alert(1)>"
        self.client.force_login(self.staff)
        self.client.post(reverse("notice-create"), {"title": xss_title, "body": xss_body})
        ann = Announcement.objects.get()

        self.client.force_login(self.player)
        for url in (reverse("notice-list"), reverse("notice-detail", args=[ann.pk]), reverse("home")):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "&lt;script&gt;")
                self.assertNotContains(response, "<script>alert", html=False)
                self.assertNotContains(response, "<img src=x onerror=alert(1)>", html=False)
                self.assertIn("Content-Security-Policy", response)
                self.assertIn("default-src 'self'", response["Content-Security-Policy"])

    def test_title_and_body_length_validation(self):
        self.client.force_login(self.staff)
        cases = [
            {"title": "   ", "body": "有效正文"},
            {"title": "字" * 81, "body": "有效正文"},
            {"title": "有效标题", "body": "   "},
            {"title": "有效标题", "body": "文" * 5001},
        ]
        for payload in cases:
            with self.subTest(title_len=len(payload["title"]), body_len=len(payload["body"])):
                response = self.client.post(reverse("notice-create"), payload)
                self.assertEqual(response.status_code, 400)
        self.assertEqual(Announcement.objects.count(), 0)

    def test_missing_csrf_token_rejected(self):
        ann = Announcement.objects.create(
            title="CSRF 校验",
            body="内容",
            status=AnnouncementStatus.PUBLISHED,
            author=self.staff,
        )
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.staff)
        self.assertEqual(
            csrf_client.post(reverse("notice-create"), {"title": "a", "body": "b"}).status_code,
            403,
        )
        self.assertEqual(
            csrf_client.post(reverse("notice-edit", args=[ann.pk]), {"title": "a", "body": "b"}).status_code,
            403,
        )
        self.assertEqual(
            csrf_client.post(reverse("notice-withdraw", args=[ann.pk])).status_code,
            403,
        )
        self.assertEqual(
            csrf_client.post(reverse("notice-publish", args=[ann.pk])).status_code,
            403,
        )
