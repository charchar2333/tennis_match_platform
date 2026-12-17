"""校园运动百科、社团分级自治与跨社团水平越权防护测试。对应 TM-13、TM-18。"""
from datetime import timedelta

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditLog
from matches.models import Tournament
from org.models import Role, User, WorkGroup
from sports.models import SportProfile


class SportsPortalAndPermissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tennis_club = WorkGroup.objects.create(name="测试网球社")
        cls.badminton_club = WorkGroup.objects.create(name="测试羽毛球社")
        cls.other_club = WorkGroup.objects.create(name="测试壁球社")

        cls.manager = User.objects.create_user(
            "sp_manager", password="Password1", role=Role.MANAGER, work_group=cls.tennis_club,
        )
        cls.tennis_staff = User.objects.create_user(
            "sp_tennis_staff", password="Password1", role=Role.STAFF, work_group=cls.tennis_club,
        )
        cls.badminton_staff = User.objects.create_user(
            "sp_badminton_staff", password="Password1", role=Role.STAFF, work_group=cls.badminton_club,
        )
        cls.unassigned_staff = User.objects.create_user(
            "sp_lonely_staff", password="Password1", role=Role.STAFF, work_group=None,
        )
        cls.player = User.objects.create_user(
            "sp_player", password="Password1", role=Role.PLAYER, work_group=cls.tennis_club,
        )
        cls.referee = User.objects.create_user(
            "sp_referee", password="Password1", role=Role.REFEREE, work_group=cls.tennis_club,
        )

    def setUp(self):
        self.tennis = SportProfile.objects.get(slug="tennis")
        self.tennis.club_group = self.tennis_club
        self.tennis.save()
        self.badminton = SportProfile.objects.get(slug="badminton")
        self.badminton.club_group = self.badminton_club
        self.badminton.save()

    def _edit_payload(self, **overrides):
        data = {
            "name": "网球",
            "english_name": "Campus Tennis",
            "icon_name": "racket",
            "difficulty": "intermediate",
            "tagline": "更新后的网球一句话导览",
            "campus_venues": "东区 1–6 号硬地场",
            "overview": "更新后的校园网球运动简介内容。",
            "rules_summary": "更新后的单打计分规则速览。",
            "equipment_guide": "更新后的新手球拍与网球鞋选购指南。",
            "club_intro": "每周二四晚组织校队与社团联训。",
        }
        data.update(overrides)
        return data

    def test_default_five_sports_seeded_and_publicly_browsable(self):
        slugs = set(SportProfile.objects.values_list("slug", flat=True))
        self.assertTrue({"tennis", "badminton", "table-tennis", "pickleball", "basketball-1v1"}.issubset(slugs))

        list_resp = self.client.get(reverse("sports-list"))
        self.assertEqual(list_resp.status_code, 200)
        for name in ("网球", "羽毛球", "乒乓球", "匹克球", "篮球单挑"):
            self.assertContains(list_resp, name)
        self.assertIn("default-src 'self'", list_resp["Content-Security-Policy"])

        detail_resp = self.client.get(reverse("sports-detail", args=["pickleball"]))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, "双跳规则")

        home_resp = self.client.get(reverse("home"))
        self.assertEqual(home_resp.status_code, 200)
        self.assertContains(home_resp, "匹克球")

    def test_manager_can_create_sport_and_bind_club_writes_audit(self):
        self.client.force_login(self.manager)
        payload = self._edit_payload(
            slug="squash",
            name="壁球",
            english_name="Campus Squash",
            icon_name="racket",
            difficulty="all",
            club_group=self.other_club.pk,
            sort_order=6,
        )
        resp = self.client.post(reverse("sports-create"), payload)
        self.assertRedirects(resp, reverse("sports-detail", args=["squash"]))
        created = SportProfile.objects.get(slug="squash")
        self.assertEqual(created.club_group_id, self.other_club.pk)
        self.assertTrue(AuditLog.objects.filter(actor=self.manager, action="sport_create").exists())

    def test_non_manager_cannot_create_sport(self):
        create_url = reverse("sports-create")
        self.assertRedirects(self.client.get(create_url), f"{reverse('login')}?next={create_url}")
        for user in (self.tennis_staff, self.player, self.referee):
            with self.subTest(role=user.role):
                self.client.force_login(user)
                self.assertEqual(self.client.get(create_url).status_code, 403)
                self.assertEqual(
                    self.client.post(create_url, self._edit_payload(slug="forged", name="越权运动")).status_code,
                    403,
                )
        self.assertFalse(SportProfile.objects.filter(slug="forged").exists())

    def test_same_club_staff_can_edit_and_cannot_tamper_club_group_or_slug(self):
        """TM-13：同社团 staff 可编辑本社团专栏，但伪造 club_group/slug/role 均无效。"""
        self.client.force_login(self.tennis_staff)
        edit_url = reverse("sports-edit", args=["tennis"])
        self.assertEqual(self.client.get(edit_url).status_code, 200)

        resp = self.client.post(
            edit_url,
            self._edit_payload(
                tagline="网球社秋季更新导览",
                club_group=self.badminton_club.pk,
                slug="hijacked",
                role=Role.MANAGER,
                sort_order=99,
            ),
        )
        self.assertRedirects(resp, reverse("sports-detail", args=["tennis"]))
        self.tennis.refresh_from_db()
        self.assertEqual(self.tennis.tagline, "网球社秋季更新导览")
        self.assertEqual(self.tennis.club_group_id, self.tennis_club.pk)
        self.assertEqual(self.tennis.slug, "tennis")
        self.assertTrue(AuditLog.objects.filter(actor=self.tennis_staff, action="sport_update").exists())

    def test_cross_club_and_unassigned_staff_forbidden_horizontal_privilege_escalation(self):
        """TM-13：跨社团 staff 与未分组 staff 编辑他人社团专栏一律返回 403。"""
        edit_url = reverse("sports-edit", args=["tennis"])
        for intruder in (self.badminton_staff, self.unassigned_staff, self.player, self.referee):
            with self.subTest(user=intruder.username):
                self.client.force_login(intruder)
                self.assertEqual(self.client.get(edit_url).status_code, 403)
                self.assertEqual(
                    self.client.post(edit_url, self._edit_payload(tagline="恶意篡改")).status_code,
                    403,
                )
        self.tennis.refresh_from_db()
        self.assertNotEqual(self.tennis.tagline, "恶意篡改")

    def test_manager_can_update_club_group_and_duplicate_club_is_rejected(self):
        self.client.force_login(self.manager)
        edit_url = reverse("sports-edit", args=["tennis"])
        dup_resp = self.client.post(
            edit_url,
            self._edit_payload(club_group=self.badminton_club.pk, sort_order=1),
        )
        self.assertEqual(dup_resp.status_code, 400)
        self.assertContains(dup_resp, "已绑定其他运动专栏", status_code=400)

        ok_resp = self.client.post(
            edit_url,
            self._edit_payload(club_group=self.other_club.pk, sort_order=1),
        )
        self.assertRedirects(ok_resp, reverse("sports-detail", args=["tennis"]))
        self.tennis.refresh_from_db()
        self.assertEqual(self.tennis.club_group_id, self.other_club.pk)

    def test_xss_payload_in_sport_profile_is_escaped_and_csrf_enforced(self):
        """TM-18：科普内容含恶意脚本时按纯文本转义，不执行脚本，且写接口校验 CSRF。"""
        self.client.force_login(self.tennis_staff)
        edit_url = reverse("sports-edit", args=["tennis"])
        xss = '<script>alert("sport_xss")</script>'
        resp = self.client.post(edit_url, self._edit_payload(overview=xss, club_intro=xss))
        self.assertRedirects(resp, reverse("sports-detail", args=["tennis"]))
        detail = self.client.get(reverse("sports-detail", args=["tennis"]))
        self.assertContains(detail, "&lt;script&gt;alert(&quot;sport_xss&quot;)&lt;/script&gt;")
        self.assertNotContains(detail, "<script>alert", html=False)

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.tennis_staff)
        rejected = csrf_client.post(edit_url, self._edit_payload())
        self.assertEqual(rejected.status_code, 403)

    def test_sport_detail_respects_tournament_visibility_scope(self):
        now = timezone.now()
        pub_event = Tournament.objects.create(
            name="公开羽毛球杯",
            sport="badminton",
            signup_start=now - timedelta(hours=1),
            signup_end=now + timedelta(days=1),
            published=True,
        )
        draft_event = Tournament.objects.create(
            name="内部草稿羽球赛",
            sport="badminton",
            signup_start=now - timedelta(hours=1),
            signup_end=now + timedelta(days=1),
            published=False,
        )
        url = reverse("sports-detail", args=["badminton"])

        anon = self.client.get(url)
        self.assertNotContains(anon, pub_event.name)
        self.assertNotContains(anon, draft_event.name)

        self.client.force_login(self.player)
        player_page = self.client.get(url)
        self.assertContains(player_page, pub_event.name)
        self.assertNotContains(player_page, draft_event.name)

        self.client.force_login(self.badminton_staff)
        staff_page = self.client.get(url)
        self.assertContains(staff_page, pub_event.name)
        self.assertContains(staff_page, draft_event.name)
