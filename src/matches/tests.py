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
            {"winner_id": self.player.id},
        )
        self.assertEqual(response.status_code, 200)
        fixture.refresh_from_db()
        self.assertTrue(fixture.result_published)
        self.assertEqual(fixture.winner_id, self.player.id)
