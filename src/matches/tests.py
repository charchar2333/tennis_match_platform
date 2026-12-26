"""报名范围、报名时段、赛制说明、比分确认（R04）与排赛/缺席冲突复核（R02、R03）。主责：周启泰。"""
from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from leave.models import LeaveRequest, LeaveStatus
from matches.models import Fixture, Registration, Tournament
from matches.services import MatchError, RegistrationError, claim_fixture, register_player, save_fixture
from org.models import Role, User, WorkGroup


class MatchFlowTests(TestCase):
    def setUp(self):
        now = timezone.now()
        self.group = WorkGroup.objects.create(name="一组")
        self.player = self._user("pa", Role.PLAYER)
        self.other = self._user("pb", Role.PLAYER)
        self.third = self._user("pc", Role.PLAYER)
        self.fourth = self._user("pd", Role.PLAYER)
        self.staff = self._user("staffm", Role.STAFF)
        self.referee = self._user("refm", Role.REFEREE)
        self.referee_b = self._user("refb", Role.REFEREE)
        self.open_event = Tournament.objects.create(
            name="公开组",
            format_note="一盘 6 局平局决胜（6–6 抢七）",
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

    def test_staff_can_publish_result_and_score_change_invalidates_confirmation_r04(self):
        fixture = Fixture.objects.create(
            tournament=self.open_event,
            player_a=self.player,
            player_b=self.other,
            scheduled_at=timezone.now() + timedelta(hours=3),
            court="一号场",
            schedule_published=True,
        )
        self.client.force_login(self.staff)
        recorded = self.client.post(
            f"/matches/fixtures/{fixture.id}/result/",
            {"winner_id": self.player.id, "loser_id": self.other.id, "score_summary": "6–4"},
        )
        self.assertEqual(recorded.status_code, 302)
        fixture.refresh_from_db()
        old_revision = fixture.revision

        # R04：另一页面把比分从 6–4 改为 7–5，胜方不变 -> 旧确认与缺失版本均须失效，排名不变
        Fixture.objects.filter(pk=fixture.pk).update(score_summary="7–5")
        self.assertEqual(
            self.client.post(
                f"/matches/fixtures/{fixture.id}/publish/",
                {"winner_id": self.player.id, "result_revision": old_revision},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                f"/matches/fixtures/{fixture.id}/publish/",
                {"winner_id": self.player.id},
            ).status_code,
            400,
        )
        fixture.refresh_from_db()
        self.assertFalse(fixture.result_published)
        detail_before = self.client.get(reverse("tournament-detail", args=[self.open_event.pk]))
        self.assertEqual(detail_before.context["ranking"], [])

        # 重新核对最新比分版本后发布成功
        response = self.client.post(
            f"/matches/fixtures/{fixture.id}/publish/",
            {"winner_id": self.player.id, "result_revision": fixture.revision},
        )
        self.assertEqual(response.status_code, 200)
        fixture.refresh_from_db()
        self.assertTrue(fixture.result_published)
        self.assertEqual(fixture.score_summary, "7–5")
        detail_after = self.client.get(reverse("tournament-detail", args=[self.open_event.pk]))
        self.assertContains(detail_after, "7–5")
        self.assertContains(detail_after, f"<td>{self.player.username}</td><td>1</td>")

    def test_cross_tournament_court_person_interval_and_claim_conflicts_r03(self):
        second_event = Tournament.objects.create(
            name="校网球社挑战赛",
            signup_start=self.open_event.signup_start,
            signup_end=self.open_event.signup_end,
            published=True,
        )
        for ev in (self.open_event, second_event):
            for p in (self.player, self.other, self.third, self.fourth):
                Registration.objects.create(tournament=ev, player=p)

        base_at = (timezone.now() + timedelta(days=2)).replace(microsecond=0)
        first = save_fixture(
            self.staff,
            self.open_event,
            player_a=self.player,
            player_b=self.other,
            referee=self.referee,
            court="东区一号场",
            scheduled_at=base_at,
            interval_minutes=60,
        )
        # 同球场间隔内冲突（30 分钟 < 60 分钟）
        with self.assertRaises(MatchError):
            save_fixture(
                self.staff,
                second_event,
                player_a=self.third,
                player_b=self.fourth,
                referee=None,
                court="东区一号场",
                scheduled_at=base_at + timedelta(minutes=30),
            )
        # 跨赛事同选手冲突
        with self.assertRaises(MatchError):
            save_fixture(
                self.staff,
                second_event,
                player_a=self.player,
                player_b=self.third,
                referee=None,
                court="东区二号场",
                scheduled_at=base_at + timedelta(minutes=45),
            )
        # 手工将第一场的间隔编辑为 90 分钟后，+75 分钟的场次也应被拦截
        save_fixture(
            self.staff,
            self.open_event,
            player_a=self.player,
            player_b=self.other,
            referee=self.referee,
            court="东区一号场",
            scheduled_at=base_at,
            fixture=first,
            interval_minutes=90,
        )
        with self.assertRaises(MatchError):
            save_fixture(
                self.staff,
                second_event,
                player_a=self.third,
                player_b=self.fourth,
                referee=None,
                court="东区一号场",
                scheduled_at=base_at + timedelta(minutes=75),
            )
        # 裁判同时认领同时间另一场必须失败
        Fixture.objects.filter(pk=first.pk).update(schedule_published=True)
        other_court_game = save_fixture(
            self.staff,
            second_event,
            player_a=self.third,
            player_b=self.fourth,
            referee=None,
            court="东区二号场",
            scheduled_at=base_at + timedelta(minutes=30),
        )
        Fixture.objects.filter(pk=other_court_game.pk).update(schedule_published=True)
        with self.assertRaises(MatchError):
            claim_fixture(self.referee, other_court_game)
        claim_fixture(self.referee_b, other_court_game)

    def test_multi_person_leave_blocks_partial_fix_and_preserves_history_r02(self):
        for p in (self.player, self.other, self.third):
            Registration.objects.create(tournament=self.open_event, player=p)
        start = (timezone.now() + timedelta(days=2)).replace(microsecond=0)
        game = save_fixture(
            self.staff,
            self.open_event,
            player_a=self.player,
            player_b=self.other,
            referee=self.referee,
            court="东区一号场",
            scheduled_at=start,
            interval_minutes=60,
        )
        Fixture.objects.filter(pk=game.pk).update(schedule_published=True)
        game.refresh_from_db()

        leave_player = LeaveRequest.objects.create(
            applicant=self.player, fixture=game, reason="专业课考试", status=LeaveStatus.APPROVED
        )
        leave_ref = LeaveRequest.objects.create(
            applicant=self.referee, fixture=game, reason="实验值班", status=LeaveStatus.APPROVED
        )

        # 仅更换主裁而遗漏已获批请假的选手 -> 拒绝保存
        with self.assertRaises(MatchError):
            save_fixture(
                self.staff,
                self.open_event,
                player_a=self.player,
                player_b=self.other,
                referee=self.referee_b,
                court="东区一号场",
                scheduled_at=start,
                fixture=game,
            )

        # 再增加另一名选手获批请假（双方选手均请假），仅换其中一人 -> 仍拒绝
        leave_other = LeaveRequest.objects.create(
            applicant=self.other, fixture=game, reason="校医院复诊", status=LeaveStatus.APPROVED
        )
        with self.assertRaises(MatchError):
            save_fixture(
                self.staff,
                self.open_event,
                player_a=self.third,
                player_b=self.other,
                referee=self.referee_b,
                court="东区一号场",
                scheduled_at=start,
                fixture=game,
            )

        # 完整改期到 2 小时后 -> 允许保存，且原请假审批记录完好保留（原时段字段由 leave 模块负责持久化）
        new_start = start + timedelta(hours=2)
        save_fixture(
            self.staff,
            self.open_event,
            player_a=self.player,
            player_b=self.other,
            referee=self.referee,
            court="东区一号场",
            scheduled_at=new_start,
            fixture=game,
        )
        game.refresh_from_db()
        self.assertEqual(game.scheduled_at, new_start)
        for lv in (leave_player, leave_ref, leave_other):
            lv.refresh_from_db()
            self.assertEqual(lv.status, LeaveStatus.APPROVED)
