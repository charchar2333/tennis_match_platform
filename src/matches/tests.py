"""报名范围、报名时段与赛果状态。主责：周启泰。"""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from matches.models import Fixture, Registration, Tournament
from matches.services import RegistrationError, register_player
from org.models import Role, User, WorkGroup


class MatchFlowTests(TestCase):
    def setUp(self):
        now = timezone.now()
        self.group = WorkGroup.objects.create(name="一组")
        self.player = self._user("pa", Role.PLAYER)
        self.other = self._user("pb", Role.PLAYER)
        self.staff = self._user("staffm", Role.STAFF)
        self.referee = self._user("refm", Role.REFEREE)
        self.open_event = Tournament.objects.create(
            name="公开组",
            signup_start=now - timedelta(days=1),
            signup_end=now + timedelta(days=1),
            published=True,
        )
        self.closed_event = Tournament.objects.create(
            name="已截止",
            signup_start=now - timedelta(days=3),
            signup_end=now - timedelta(days=1),
            published=True,
        )

    def _user(self, name, role):
        user = User.objects.create_user(name, password="player123")
        user.role = role
        user.work_group = self.group
        user.save()
        return user

    def test_deadline_and_duplicate_do_not_add_rows(self):
        before = Registration.objects.count()
        with self.assertRaises(RegistrationError):
            register_player(self.player, self.closed_event)
        register_player(self.player, self.open_event)
        with self.assertRaises(RegistrationError):
            register_player(self.player, self.open_event)
        self.assertEqual(Registration.objects.count(), before + 1)

    def test_player_cannot_read_another_registration(self):
        own = register_player(self.player, self.open_event)
        other_event = Tournament.objects.create(
            name="另一项",
            signup_start=self.open_event.signup_start,
            signup_end=self.open_event.signup_end,
            published=True,
        )
        theirs = register_player(self.other, other_event)
        self.client.force_login(self.player)
        hidden = self.client.get(f"/matches/registrations/{theirs.id}/")
        self.assertEqual(hidden.status_code, 404)
        self.assertNotContains(hidden, self.other.username, status_code=404)
        visible = self.client.get(f"/matches/registrations/{own.id}/")
        self.assertEqual(visible.status_code, 200)
        self.client.force_login(self.referee)
        self.assertEqual(
            self.client.get(f"/matches/registrations/{own.id}/").status_code,
            404,
        )
        self.client.force_login(self.staff)
        self.assertEqual(
            self.client.get(f"/matches/registrations/{theirs.id}/").status_code,
            200,
        )

    def test_direct_publish_flag_is_rejected(self):
        fixture = Fixture.objects.create(
            tournament=self.open_event,
            player_a=self.player,
            player_b=self.other,
        )
        self.client.force_login(self.staff)
        response = self.client.post(
            f"/matches/fixtures/{fixture.id}/publish/",
            {
                "winner_id": self.player.id,
                "result_published": "true",
            },
        )
        self.assertEqual(response.status_code, 400)
        fixture.refresh_from_db()
        self.assertFalse(fixture.result_published)
        self.assertIsNone(fixture.winner_id)

    def test_staff_can_publish_result(self):
        fixture = Fixture.objects.create(
            tournament=self.open_event,
            player_a=self.player,
            player_b=self.other,
            schedule_published=True,
        )
        self.client.force_login(self.staff)
        recorded = self.client.post(
            f"/matches/fixtures/{fixture.id}/result/",
            {"winner_id": self.player.id, "loser_id": self.other.id},
        )
        self.assertEqual(recorded.status_code, 302)
        response = self.client.post(
            f"/matches/fixtures/{fixture.id}/publish/",
            {"winner_id": self.player.id, "result_revision": Fixture.objects.get(pk=fixture.pk).revision},
        )
        self.assertEqual(response.status_code, 200)
        fixture.refresh_from_db()
        self.assertTrue(fixture.result_published)
        self.assertEqual(fixture.winner_id, self.player.id)


class MultiSportAndScoreTests(TestCase):
    def setUp(self):
        now = timezone.now().replace(microsecond=0)
        self.club = WorkGroup.objects.create(name="羽球演示社")
        self.staff = User.objects.create_user("ms_staff", password="Password1", role=Role.STAFF, work_group=self.club)
        self.player_a = User.objects.create_user("ms_player_a", password="Password1", role=Role.PLAYER, work_group=self.club)
        self.player_b = User.objects.create_user("ms_player_b", password="Password1", role=Role.PLAYER, work_group=self.club)
        self.player_c = User.objects.create_user("ms_player_c", password="Password1", role=Role.PLAYER, work_group=self.club)
        self.start = now - timedelta(hours=1)
        self.end = now + timedelta(days=2)

    def _local_str(self, dt):
        return timezone.localtime(dt).strftime("%Y-%m-%dT%H:%M:%S")

    def test_legacy_tournament_post_without_sport_defaults_to_tennis(self):
        self.client.force_login(self.staff)
        resp = self.client.post(
            "/matches/new/",
            {
                "name": "向后兼容旧表单赛事",
                "event_type": "singles",
                "signup_start": self._local_str(self.start),
                "signup_end": self._local_str(self.end),
            },
        )
        self.assertEqual(resp.status_code, 302)
        ev = Tournament.objects.get(name="向后兼容旧表单赛事")
        self.assertEqual(ev.sport, "tennis")
        self.assertEqual(ev.format_note, "")
        self.assertEqual(ev.host_club_id, self.club.pk)

    def test_multi_sport_creation_and_catalog_sport_filtering(self):
        self.client.force_login(self.staff)
        resp = self.client.post(
            "/matches/new/",
            {
                "name": "校园羽毛球精英单打",
                "sport": "badminton",
                "event_type": "singles",
                "format_note": "21 分三局两胜",
                "signup_start": self._local_str(self.start),
                "signup_end": self._local_str(self.end),
            },
        )
        self.assertEqual(resp.status_code, 302)
        badminton_ev = Tournament.objects.get(name="校园羽毛球精英单打")
        badminton_ev.published = True
        badminton_ev.save()

        pickle_ev = Tournament.objects.create(
            name="校园匹克球体验杯",
            sport="pickleball",
            format_note="11 分双跳制",
            signup_start=self.start,
            signup_end=self.end,
            published=True,
        )

        self.client.force_login(self.player_a)
        only_badminton = self.client.get("/matches/", {"sport": "badminton"})
        self.assertContains(only_badminton, badminton_ev.name)
        self.assertContains(only_badminton, "21 分三局两胜")
        self.assertNotContains(only_badminton, pickle_ev.name)

        only_pickle = self.client.get("/matches/", {"sport": "pickleball", "status": "open"})
        self.assertContains(only_pickle, pickle_ev.name)
        self.assertNotContains(only_pickle, badminton_ev.name)

        invalid_sport = self.client.get("/matches/", {"sport": "invalid-sport"})
        self.assertContains(invalid_sport, badminton_ev.name)
        self.assertContains(invalid_sport, pickle_ev.name)

    def test_score_summary_recorded_published_and_cleared_on_player_swap(self):
        from matches.services import save_fixture

        ev = Tournament.objects.create(
            name="羽球比分测试赛",
            sport="badminton",
            signup_start=self.start,
            signup_end=self.end,
            published=True,
        )
        for p in (self.player_a, self.player_b, self.player_c):
            Registration.objects.create(tournament=ev, player=p)
        fixture = Fixture.objects.create(
            tournament=ev,
            player_a=self.player_a,
            player_b=self.player_b,
            court="1号羽球场",
            scheduled_at=self.end,
            schedule_published=True,
        )

        self.client.force_login(self.staff)
        rec = self.client.post(
            f"/matches/fixtures/{fixture.pk}/result/",
            {"winner_id": self.player_a.pk, "loser_id": self.player_b.pk, "score_summary": "21-18, 21-15"},
        )
        self.assertEqual(rec.status_code, 302)
        fixture.refresh_from_db()
        self.assertEqual(fixture.score_summary, "21-18, 21-15")

        # Swapping player before result publication must clear both winner and score_summary.
        save_fixture(
            self.staff,
            ev,
            player_a=self.player_c,
            player_b=self.player_b,
            referee=None,
            court="1号羽球场",
            scheduled_at=self.end,
            fixture=fixture,
        )
        fixture.refresh_from_db()
        self.assertIsNone(fixture.winner_id)
        self.assertEqual(fixture.score_summary, "")

        # Re-record and publish with score_summary and verify ranking HTML contract preserved.
        self.client.post(
            f"/matches/fixtures/{fixture.pk}/result/",
            {"winner_id": self.player_c.pk, "loser_id": self.player_b.pk, "score_summary": "21-12, 21-14"},
        )
        pub = self.client.post(f"/matches/fixtures/{fixture.pk}/publish/", {"winner_id": self.player_c.pk, "result_revision": Fixture.objects.get(pk=fixture.pk).revision})
        self.assertEqual(pub.status_code, 200)
        detail = self.client.get(f"/matches/{ev.pk}/")
        self.assertContains(detail, "21-12, 21-14")
        self.assertContains(detail, "<td>ms_player_c</td><td>1</td>")
        self.assertContains(detail, "<td>ms_player_b</td><td>0</td>")

    def test_score_summary_rejects_control_chars_and_escapes_html(self):
        ev = Tournament.objects.create(
            name="比分安全校验赛",
            sport="tennis",
            signup_start=self.start,
            signup_end=self.end,
            published=True,
        )
        fixture = Fixture.objects.create(
            tournament=ev,
            player_a=self.player_a,
            player_b=self.player_b,
            court="一号场",
            scheduled_at=self.end,
            schedule_published=True,
        )
        self.client.force_login(self.staff)
        bad = self.client.post(
            f"/matches/fixtures/{fixture.pk}/result/",
            {"winner_id": self.player_a.pk, "loser_id": self.player_b.pk, "score_summary": "6-4\x07"},
        )
        self.assertEqual(bad.status_code, 400)

        xss = self.client.post(
            f"/matches/fixtures/{fixture.pk}/result/",
            {"winner_id": self.player_a.pk, "loser_id": self.player_b.pk, "score_summary": "<script>1</script>"},
        )
        self.assertEqual(xss.status_code, 302)
        self.client.post(f"/matches/fixtures/{fixture.pk}/publish/", {"winner_id": self.player_a.pk, "result_revision": Fixture.objects.get(pk=fixture.pk).revision})
        detail = self.client.get(f"/matches/{ev.pk}/")
        self.assertContains(detail, "&lt;script&gt;1&lt;/script&gt;")
        self.assertNotContains(detail, "<script>1</script>", html=False)
