from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditLog
from matches.models import Registration, Tournament
from matches.services import tournament_revision
from org.models import Role, User


class EventEditTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user("operator", role=Role.STAFF)
        cls.player = User.objects.create_user("p1", role=Role.PLAYER)
        now = timezone.now().replace(microsecond=0)
        cls.event = Tournament.objects.create(name="春季赛", signup_start=now-timedelta(days=1),
                                              signup_end=now+timedelta(days=1))

    def setUp(self):
        self.client.force_login(self.staff)
        self.url = reverse("tournament-edit", args=[self.event.pk])
        self.detail = reverse("tournament-detail", args=[self.event.pk])

    def submit(self, **extra):
        data = dict(name="新名称", format_note="单盘", signup_start=self.event.signup_start.isoformat(),
                    signup_end=self.event.signup_end.isoformat(), revision=tournament_revision(self.event))
        return self.client.post(self.url, {**data, **extra})

    def test_draft_and_audit(self):
        self.assertContains(self.client.get(self.detail), self.url)
        page = self.client.get(self.url)
        self.assertContains(page, "保存修改")
        self.assertContains(page, timezone.localtime(self.event.signup_start).strftime("%Y-%m-%dT%H:%M:%S"))
        self.assertRedirects(self.submit(), self.detail)
        self.event.refresh_from_db()
        self.assertFalse(self.event.published)
        self.assertEqual(self.event.format_note, "单盘")
        log = AuditLog.objects.get(action="tournament_edit", actor=self.staff)
        self.assertIn("春季赛", log.before_state)
        self.assertIn("新名称", log.after_state)

    def test_published_with_registrations(self):
        self.event.published = True
        self.event.save()
        reg = Registration.objects.create(tournament=self.event, player=self.player)
        self.assertContains(self.client.get(self.url), "已有 1 人报名")
        self.assertEqual(self.submit(signup_start=timezone.now().isoformat()).status_code, 400)
        self.assertEqual(self.submit(signup_end=(timezone.now()-timedelta(hours=1)).isoformat()).status_code, 400)
        end = self.event.signup_end + timedelta(days=2)
        self.assertRedirects(self.submit(signup_end=end.isoformat()), self.detail)
        self.event.refresh_from_db()
        self.assertTrue(self.event.published)
        self.assertEqual(self.event.signup_end, end)
        self.assertTrue(self.event.registrations.filter(pk=reg.pk).exists())

    def test_non_staff(self):
        for role in (Role.PLAYER, Role.REFEREE):
            self.player.role = role
            self.player.save()
            self.client.force_login(self.player)
            self.assertEqual(self.client.get(self.url).status_code, 403)
            self.assertEqual(self.submit().status_code, 403)

    def test_invalid_and_stale(self):
        self.assertEqual(self.submit(published="true").status_code, 400)
        self.assertEqual(self.submit(signup_end=self.event.signup_start.isoformat()).status_code, 400)
        Tournament.objects.filter(pk=self.event.pk).update(name="另一个人已改")
        self.assertContains(self.submit(), "重新编辑", status_code=400)
        self.assertFalse(AuditLog.objects.filter(action="tournament_edit").exists())

    def test_audit_failure_rolls_back(self):
        with patch("matches.services.record", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.submit()
        self.event.refresh_from_db()
        self.assertEqual(self.event.name, "春季赛")
