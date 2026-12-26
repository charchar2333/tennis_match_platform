"""赛事公告发布、编辑、撤回、关联赛事校验与 XSS 转义测试（UC-06、UC-07、SEC-REQ-03、A03）。主责：周启泰。"""
from datetime import timedelta

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditLog
from matches.models import Tournament
from notice.models import Announcement, AnnouncementStatus
from org.models import Role, User, WorkGroup


class NoticeLifecycleTests(TestCase):
    def setUp(self):
        now = timezone.now()
        group = WorkGroup.objects.create(name="网球社通知组")
        self.staff = User.objects.create_user("notice_staff", password="Password123", role=Role.STAFF, work_group=group)
        self.manager = User.objects.create_user("notice_mgr", password="Password123", role=Role.MANAGER, work_group=group)
        self.player = User.objects.create_user("notice_player", password="Password123", role=Role.PLAYER, work_group=group)
        self.referee = User.objects.create_user("notice_ref", password="Password123", role=Role.REFEREE, work_group=group)
        self.published_event = Tournament.objects.create(
            name="秋季网球单打公开赛",
            signup_start=now - timedelta(hours=2),
            signup_end=now + timedelta(days=2),
            published=True,
        )
        self.draft_event = Tournament.objects.create(
            name="未发布内部草稿赛",
            signup_start=now - timedelta(hours=2),
            signup_end=now + timedelta(days=2),
            published=False,
        )

    def test_empty_list_prompts_no_notices(self):
        self.client.force_login(self.player)
        resp = self.client.get(reverse("notice-list"))
        self.assertContains(resp, "暂无通知")

    def test_publish_escape_edit_and_withdraw_hides_body_a03(self):
        self.client.force_login(self.staff)
        xss_body = "周六东区一号场签到 <script>alert('xss')</script> 请准时参加"
        resp = self.client.post(
            reverse("notice-create"),
            {
                "title": "开赛签到通知 <img src=x onerror=alert(1)>",
                "tournament": self.published_event.pk,
                "body": xss_body,
            },
        )
        self.assertEqual(resp.status_code, 302)
        notice = Announcement.objects.get()
        self.assertEqual(notice.status, AnnouncementStatus.PUBLISHED)

        # 选手可在公告详情、赛事详情与首页看到已转义文本，脚本不执行
        self.client.force_login(self.player)
        detail = self.client.get(reverse("notice-detail", args=[notice.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertIn("Content-Security-Policy", detail.headers)
        self.assertContains(detail, "&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;")
        self.assertNotContains(detail, "<script>alert", html=False)
        event_detail = self.client.get(reverse("tournament-detail", args=[self.published_event.pk]))
        self.assertContains(event_detail, "开赛签到通知")

        # 工作人员编辑更正
        self.client.force_login(self.staff)
        edit_resp = self.client.post(
            reverse("notice-edit", args=[notice.pk]),
            {
                "title": "开赛签到通知（已更正时间）",
                "tournament": self.published_event.pk,
                "body": "改至周六 15:00 在东区二号场签到。",
            },
        )
        self.assertEqual(edit_resp.status_code, 302)

        # 撤回后：读者访问原链接得 404 不返回正文；工作人员访问原链接亦不展示正文；再次撤回提示已撤回
        withdraw_resp = self.client.post(reverse("notice-withdraw", args=[notice.pk]))
        self.assertEqual(withdraw_resp.status_code, 302)

        staff_old_link = self.client.get(reverse("notice-detail", args=[notice.pk]))
        self.assertContains(staff_old_link, "已撤回")
        self.assertNotContains(staff_old_link, "改至周六 15:00 在东区二号场签到。")

        repeat_withdraw = self.client.post(reverse("notice-withdraw", args=[notice.pk]))
        self.assertContains(repeat_withdraw, "已撤回", status_code=400)

        self.client.force_login(self.player)
        reader_old_link = self.client.get(reverse("notice-detail", args=[notice.pk]))
        self.assertEqual(reader_old_link.status_code, 404)
        self.assertNotContains(reader_old_link, "改至周六 15:00", status_code=404)

        actions = list(AuditLog.objects.order_by("pk").values_list("action", flat=True))
        self.assertEqual(actions, ["announcement_publish", "announcement_edit", "announcement_withdraw"])

    def test_invalid_or_draft_tournament_and_smuggled_status_are_rejected(self):
        self.client.force_login(self.staff)
        for bad_tournament in (99999, self.draft_event.pk):
            resp = self.client.post(
                reverse("notice-create"),
                {"title": "无效关联测试", "tournament": bad_tournament, "body": "正文内容"},
            )
            self.assertEqual(resp.status_code, 400)
        smuggled = self.client.post(
            reverse("notice-create"),
            {"title": "夹带状态", "body": "正文内容", "status": "published"},
        )
        self.assertEqual(smuggled.status_code, 400)
        self.assertEqual(Announcement.objects.count(), 0)

    def test_non_staff_and_missing_csrf_are_blocked(self):
        for user in (self.player, self.referee):
            self.client.force_login(user)
            self.assertEqual(
                self.client.post(reverse("notice-create"), {"title": "越权", "body": "越权"}).status_code,
                403,
            )
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.staff)
        self.assertEqual(
            csrf_client.post(reverse("notice-create"), {"title": "无令牌", "body": "正文"}).status_code,
            403,
        )
