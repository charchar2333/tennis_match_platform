"""网球社指南维护、核实边界与输出转义测试（UC-17、SEC-REQ-03、A03）。主责：周启泰。"""
from datetime import date

from django.test import TestCase
from django.urls import reverse

from guide.models import GuideCategory, GuideEntry
from org.models import Role, User, WorkGroup


class TennisGuideTests(TestCase):
    def setUp(self):
        group = WorkGroup.objects.create(name="网球社指南组")
        self.staff = User.objects.create_user("guide_staff", password="Password123", role=Role.STAFF, work_group=group)
        self.player = User.objects.create_user("guide_player", password="Password123", role=Role.PLAYER, work_group=group)

    def test_verified_guide_requires_source_and_date_and_hides_unverified_contacts(self):
        self.client.force_login(self.staff)
        # 勾选公开展示但未填来源与核实日期 -> 拒绝
        missing_meta = self.client.post(
            reverse("guide-create"),
            {
                "category": GuideCategory.COURTS,
                "title": "东区网球场说明",
                "content": "请穿网球鞋入场",
                "is_verified": "on",
            },
        )
        self.assertEqual(missing_meta.status_code, 400)
        self.assertEqual(GuideEntry.objects.count(), 0)

        # 保存已核实正文，但开放时间和联系人未勾选核实 + 含特殊脚本标签（A03）
        created = self.client.post(
            reverse("guide-create"),
            {
                "category": GuideCategory.COURTS,
                "title": "东区网球场使用规范",
                "content": "仅限单打训练与比赛 <script>alert('guide')</script>",
                "source_note": "校网球社 2026 场地规程",
                "verified_date": date.today().isoformat(),
                "is_verified": "on",
                "open_hours": "未核实：06:00-23:00",
                "contact_info": "未核实联系人：张同学",
            },
        )
        self.assertEqual(created.status_code, 302)
        entry = GuideEntry.objects.get()

        # 选手可查看已核实正文与来源日期，但看不到未核实开放时间和联系人，且脚本被转义
        self.client.force_login(self.player)
        detail = self.client.get(reverse("guide-detail", args=[entry.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "校网球社 2026 场地规程")
        self.assertContains(detail, "&lt;script&gt;alert(&#x27;guide&#x27;)&lt;/script&gt;")
        self.assertNotContains(detail, "<script>alert", html=False)
        self.assertNotContains(detail, "未核实：06:00-23:00")
        self.assertNotContains(detail, "未核实联系人：张同学")
        self.assertContains(detail, "查阅场地使用说明不产生场地预订")

        # 尚未核实的草稿条目对选手返回 404
        unverified = GuideEntry.objects.create(
            category=GuideCategory.CLUB,
            title="待确认社团章程",
            content="内部核实中",
            is_verified=False,
            updated_by=self.staff,
        )
        self.assertEqual(self.client.get(reverse("guide-detail", args=[unverified.pk])).status_code, 404)
