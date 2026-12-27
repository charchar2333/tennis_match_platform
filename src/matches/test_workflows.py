"""UC-08–UC-16 and match-related security regression checks."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditLog
from leave.models import LeaveRequest, LeaveStatus
from matches.models import Fixture, Registration, Tournament
from matches.services import tournament_revision
from org.models import Role, User, WorkGroup


class MatchWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        group = WorkGroup.objects.create(name="赛事组")
        cls.staff = User.objects.create_user("court_staff", role=Role.STAFF, work_group=group)
        cls.manager = User.objects.create_user("court_manager", role=Role.MANAGER, work_group=group)
        cls.referee = User.objects.create_user("head_referee", role=Role.REFEREE, work_group=group)
        cls.reserve = User.objects.create_user("reserve_referee", role=Role.REFEREE, work_group=group)
        cls.player_a = User.objects.create_user("server_a", work_group=group)
        cls.player_b = User.objects.create_user("receiver_b", work_group=group)
        cls.player_c = User.objects.create_user("alternate_c", work_group=group)
        now = timezone.now().replace(microsecond=0)
        cls.event = Tournament.objects.create(
            name="已发布的测试赛事", signup_start=now - timedelta(days=1),
            signup_end=now + timedelta(days=1), published=True,
        )

    def local_time(self, time):
        return timezone.localtime(time).strftime("%Y-%m-%dT%H:%M:%S")

    def event_data(self, **changes):
        return {
            "name": "待发布的测试赛事", "event_type": "singles",
            "signup_start": self.local_time(self.event.signup_start),
            "signup_end": self.local_time(self.event.signup_end), **changes,
        }

    def fixture_data(self, **changes):
        return {
            "player_a": self.player_a.pk, "player_b": self.player_b.pk,
            "scheduled_at": self.local_time(self.event.signup_end), "court": "一号场",
            **changes,
        }

    def enroll(self, *players):
        for player in players:
            Registration.objects.create(tournament=self.event, player=player)

    def fixture(self, **changes):
        return Fixture.objects.create(**{
            "tournament": self.event, "player_a": self.player_a, "player_b": self.player_b,
            "scheduled_at": self.event.signup_end, "court": "一号场",
            "schedule_published": True, **changes,
        })

    def post(self, name, obj, data=None, **extra):
        return self.client.post(reverse(name, args=[obj.pk]), data or {}, **extra)

    def event_page(self):
        return self.client.get(reverse("tournament-detail", args=[self.event.pk]))

    def test_home_and_catalog_never_list_drafts_for_participants(self):
        draft = Tournament.objects.create(
            name="内部草稿", signup_start=self.event.signup_start, signup_end=self.event.signup_end,
        )
        self.assertNotContains(self.client.get(reverse("home")), self.event.name)
        for user in (self.player_a, self.referee):
            self.client.force_login(user)
            self.assertNotContains(self.client.get(reverse("home")), draft.name)
            page = self.client.get(reverse("tournament-list"), {"status": "draft", "q": "内部"})
            self.assertNotContains(page, draft.name)
            self.assertContains(page, "没有匹配的赛事")
        self.client.force_login(self.manager)
        page = self.client.get(reverse("tournament-list"), {"status": "draft"})
        self.assertContains(page, draft.name)
        self.assertNotContains(page, self.event.name)

    def test_catalog_search_and_signup_boundaries_match_detail(self):
        self.client.force_login(self.player_a)
        start, end = self.event.signup_start, self.event.signup_end
        for now, status in (
            (start - timedelta(seconds=1), "upcoming"), (start, "open"),
            (end, "open"), (end + timedelta(seconds=1), "closed"),
        ):
            with self.subTest(now=now), patch("matches.catalog.timezone.now", return_value=now):
                page = self.client.get(reverse("tournament-list"), {"status": status, "q": " 测试 "})
                self.assertContains(page, self.event.name)
                self.assertEqual("确认报名" in self.event_page().content.decode(), status == "open")
        page = self.client.get(reverse("tournament-list"), {"q": '<script>alert("x")</script>'})
        self.assertContains(page, "清除筛选")
        self.assertNotContains(page, "<script>alert")

    def test_catalog_mine_is_personal_and_registration_has_feedback(self):
        self.enroll(self.player_b)
        self.client.force_login(self.player_a)
        url = reverse("tournament-list")
        self.assertNotContains(self.client.get(url, {"status": "mine"}), self.event.name)
        response = self.post("tournament-register", self.event, {"return_to": "event"}, follow=True)
        self.assertContains(response, "报名已确认")
        self.assertNotContains(response, "确认报名")
        self.assertContains(self.client.get(url, {"status": "mine"}), self.event.name)
        self.assertNotContains(self.event_page(), "报名已确认")

    def test_referee_filter_counts_only_published_vacancies(self):
        self.fixture(schedule_published=False, scheduled_at=self.event.signup_end + timedelta(hours=1))
        self.fixture(referee=self.reserve, scheduled_at=self.event.signup_end + timedelta(hours=2))
        self.fixture(result_published=True, winner=self.player_a, scheduled_at=self.event.signup_end - timedelta(hours=2))
        self.client.force_login(self.referee)
        url = reverse("tournament-list")
        self.assertNotContains(self.client.get(url, {"status": "vacant"}), self.event.name)
        fixture = self.fixture()
        page = self.client.get(url, {"status": "vacant"})
        self.assertContains(page, "1 场可认领")
        self.assertEqual(page.context["tournaments"][0].schedule_count, 3)
        self.assertContains(self.event_page(), "认领主裁", count=1)
        self.post("fixture-claim", fixture, {"return_to": "event", "revision": fixture.revision})
        self.assertNotContains(self.client.get(url, {"status": "vacant"}), self.event.name)

    def test_staff_form_explains_insufficient_roster(self):
        self.client.force_login(self.staff)
        url = reverse("fixture-create", args=[self.event.pk])
        self.enroll(self.player_a)
        self.assertContains(self.client.get(url), "已报名选手不足两人")
        self.enroll(self.player_b)
        self.assertNotContains(self.client.get(url), "已报名选手不足两人")

    def test_publish_confirmation_preserves_reviewed_winner(self):
        self.client.force_login(self.staff)
        fixture = self.fixture(winner=self.player_a, scheduled_at=timezone.now() - timedelta(hours=1))
        self.assertContains(self.event_page(), f'name="winner_id" value="{self.player_a.pk}"')
        Fixture.objects.filter(pk=fixture.pk).update(winner=self.player_b)
        response = self.post("publish-result", fixture, {
            "winner_id": self.player_a.pk, "return_to": "event",
        })
        self.assertContains(response, "发布时不能修改已登记的胜者", status_code=400)
        fixture.refresh_from_db()
        self.assertFalse(fixture.result_published)
        self.assertFalse(AuditLog.objects.filter(action="result_publish").exists())

    def test_create_and_publish_draft(self):
        self.client.force_login(self.staff)
        response = self.client.post(reverse("tournament-create"), self.event_data())
        self.assertEqual(response.status_code, 302)
        event = Tournament.objects.get(name=self.event_data()["name"])
        self.assertFalse(event.published)
        self.assertEqual(event.signup_end, self.event.signup_end)
        self.assertEqual(self.post("tournament-publish", event, {"revision": tournament_revision(event)}).status_code, 200)
        event.refresh_from_db()
        self.assertTrue(event.published)
        self.assertEqual(AuditLog.objects.filter(actor=self.staff, action="tournament_publish").count(), 1)

    def test_unsupported_doubles_is_rejected(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post(
            reverse("tournament-create"), self.event_data(event_type="doubles"),
        ).status_code, 400)
        self.assertEqual(Tournament.objects.count(), 1)

    def test_signup_end_must_follow_start(self):
        self.client.force_login(self.staff)
        data = self.event_data(signup_end=self.local_time(self.event.signup_start))
        self.assertEqual(self.client.post(reverse("tournament-create"), data).status_code, 400)
        self.assertEqual(Tournament.objects.count(), 1)

    def test_manager_can_create_event(self):
        self.client.force_login(self.manager)
        self.assertEqual(self.client.post(reverse("tournament-create"), self.event_data()).status_code, 302)

    def test_open_registration_confirmed_and_audited(self):
        self.client.force_login(self.player_a)
        self.assertEqual(self.post("tournament-register", self.event, REMOTE_ADDR="192.0.2.9").status_code, 200)
        self.assertTrue(Registration.objects.filter(player=self.player_a, tournament=self.event).exists())
        log = AuditLog.objects.get(action="player_register")
        self.assertEqual((log.actor, log.ip), (self.player_a, "192.0.2.9"))

    def test_timestamp_at_signup_open_is_accepted(self):
        self.client.force_login(self.player_a)
        with patch("matches.services.timezone.now", return_value=self.event.signup_start):
            self.assertEqual(self.post("tournament-register", self.event).status_code, 200)

    def test_timestamp_at_signup_close_is_accepted(self):
        self.client.force_login(self.player_a)
        with patch("matches.services.timezone.now", return_value=self.event.signup_end):
            self.assertEqual(self.post("tournament-register", self.event).status_code, 200)

    def test_repeat_registration_has_one_audit(self):
        self.client.force_login(self.player_a)
        self.assertEqual(self.post("tournament-register", self.event).status_code, 200)
        self.assertEqual(self.post("tournament-register", self.event).status_code, 400)
        self.assertEqual(Registration.objects.count(), 1)
        self.assertEqual(AuditLog.objects.filter(action="player_register").count(), 1)

    def test_staff_list_is_event_scoped(self):
        self.enroll(self.player_a)
        other_event = Tournament.objects.create(**{
            "name": "别的赛事", "signup_start": self.event.signup_start, "signup_end": self.event.signup_end,
        })
        Registration.objects.create(tournament=other_event, player=self.player_b)
        self.client.force_login(self.staff)
        page = self.client.get(reverse("tournament-registrations", args=[self.event.pk]))
        self.assertContains(page, self.player_a.username)
        self.assertNotContains(page, self.player_b.username)

    def test_save_and_publish_fixture(self):
        self.enroll(self.player_a, self.player_b)
        self.client.force_login(self.staff)
        response = self.post("fixture-create", self.event, self.fixture_data())
        self.assertEqual(response.status_code, 302)
        fixture = self.event.fixtures.get()
        self.assertFalse(fixture.schedule_published)
        self.assertEqual(fixture.court, "一号场")
        self.assertEqual(self.post("schedule-publish", fixture, {"revision": fixture.revision}).status_code, 200)
        fixture.refresh_from_db()
        self.assertTrue(fixture.schedule_published)

    def test_pair_must_be_registered_for_same_event(self):
        self.enroll(self.player_a)
        self.client.force_login(self.staff)
        self.assertEqual(self.post("fixture-create", self.event, self.fixture_data()).status_code, 400)
        self.assertFalse(self.event.fixtures.exists())

    def test_duplicate_player_cannot_be_scheduled(self):
        self.enroll(self.player_a)
        self.client.force_login(self.staff)
        self.assertEqual(self.post("fixture-create", self.event, self.fixture_data(player_b=self.player_a.pk)).status_code, 400)

    def test_schedule_requires_court_and_time(self):
        self.enroll(self.player_a, self.player_b)
        self.client.force_login(self.staff)
        for data in (self.fixture_data(court=" "), self.fixture_data(scheduled_at="bad")):
            with self.subTest(data=data):
                self.assertEqual(self.post("fixture-create", self.event, data).status_code, 400)
        self.assertFalse(self.event.fixtures.exists())

    def test_claim_and_my_assignments(self):
        fixture = self.fixture()
        self.fixture(court="排除的场地", referee=self.reserve, scheduled_at=self.event.signup_end + timedelta(hours=1))
        self.client.force_login(self.referee)
        self.assertEqual(self.post("fixture-claim", fixture, {"revision": fixture.revision}).status_code, 200)
        page = self.client.get(reverse("my-fixtures"))
        self.assertContains(page, "一号场")
        self.assertNotContains(page, "排除的场地")

    def test_repeat_claim_never_changes_original_referee(self):
        fixture = self.fixture()
        old_rev = fixture.revision
        self.client.force_login(self.referee)
        self.assertEqual(self.post("fixture-claim", fixture, {"revision": old_rev}).status_code, 200)
        self.assertEqual(self.post("fixture-claim", fixture, {"revision": old_rev}).status_code, 409)
        self.client.force_login(self.reserve)
        fixture.refresh_from_db()
        self.assertEqual(self.post("fixture-claim", fixture, {"revision": fixture.revision}).status_code, 409)
        fixture.refresh_from_db()
        self.assertEqual(fixture.referee, self.referee)
        self.assertEqual(AuditLog.objects.filter(action="fixture_claim").count(), 1)

    def test_cannot_publish_before_registration_of_result(self):
        self.client.force_login(self.staff)
        fixture = self.fixture(scheduled_at=timezone.now() - timedelta(hours=1))
        self.assertEqual(self.post("publish-result", fixture, {"winner_id": self.player_a.pk, "result_revision": fixture.revision}).status_code, 400)
        fixture.refresh_from_db()
        self.assertIsNone(fixture.winner_id)

    def test_schedule_must_be_published_before_result_recording(self):
        self.client.force_login(self.staff)
        fixture = self.fixture(schedule_published=False, scheduled_at=timezone.now() - timedelta(hours=1))
        self.assertEqual(self.post("result-record", fixture, {
            "winner_id": self.player_a.pk, "loser_id": self.player_b.pk,
        }).status_code, 400)

    def test_result_requires_two_actual_distinct_players(self):
        self.client.force_login(self.staff)
        fixture = self.fixture(scheduled_at=timezone.now() - timedelta(hours=1))
        for loser in (self.player_a, self.player_c):
            with self.subTest(loser=loser):
                self.assertEqual(self.post("result-record", fixture, {
                    "winner_id": self.player_a.pk, "loser_id": loser.pk,
                }).status_code, 400)
        fixture.refresh_from_db()
        self.assertIsNone(fixture.winner_id)

    def test_publish_result_once_and_audit_transition(self):
        self.client.force_login(self.manager)
        fixture = self.fixture(
            winner=self.player_a,
            score_summary="6–4",
            scheduled_at=timezone.now() - timedelta(hours=1),
        )
        self.assertEqual(self.post("publish-result", fixture, {"result_revision": fixture.revision}, REMOTE_ADDR="192.0.2.12").status_code, 200)
        self.assertEqual(self.post("publish-result", fixture).status_code, 400)
        log = AuditLog.objects.get(action="result_publish")
        self.assertEqual(
            (log.actor, log.target, log.ip, log.before_state, log.after_state),
            (
                self.manager,
                f"场次 #{fixture.pk}",
                "192.0.2.12",
                "unpublished",
                f"published fixture={fixture.pk} winner={self.player_a.pk} score=6–4",
            ),
        )

    def test_standings_tie_and_event_isolation(self):
        self.fixture(winner=self.player_a, result_published=True)
        self.fixture(player_a=self.player_c, winner=self.player_c, result_published=True)
        self.fixture(winner=self.player_b)
        other_event = Tournament.objects.create(
            name="独立赛事", signup_start=self.event.signup_start,
            signup_end=self.event.signup_end, published=True,
        )
        self.fixture(tournament=other_event, winner=self.player_b, result_published=True)
        self.client.force_login(self.player_a)
        page = self.event_page()
        rows = list(page.context["ranking"])
        self.assertEqual(
            {row["player"]: (row["rank"], row["points"]) for row in rows},
            {self.player_a: (1, 1), self.player_c: (1, 1), self.player_b: (3, 0)},
        )
        self.assertContains(page, "<td>3</td><td>receiver_b</td><td>0</td>", html=False)

    def test_legacy_result_becomes_visible_when_its_schedule_is_published(self):
        self.enroll(self.player_a, self.player_b)
        fixture = self.fixture(
            schedule_published=False, result_published=True, winner=self.player_a,
            court="", scheduled_at=None,
        )
        self.client.force_login(self.player_a)
        self.assertEqual(self.event_page().context["results"], [])
        self.client.force_login(self.staff)
        url = reverse("fixture-edit", args=[self.event.pk, fixture.pk])
        revision = self.client.get(url).context["form"]["revision"].value()
        self.assertEqual(self.client.post(url, self.fixture_data(revision=revision)).status_code, 302)
        fixture.refresh_from_db()
        self.assertEqual(self.post("schedule-publish", fixture, {"revision": fixture.revision}).status_code, 200)
        fixture.refresh_from_db()
        self.assertEqual(fixture.winner, self.player_a)
        self.client.force_login(self.player_a)
        self.assertEqual(self.event_page().context["results"], [fixture])

    def test_approved_leave_then_manual_adjustment(self):
        self.enroll(self.player_a, self.player_b, self.player_c)
        fixture = self.fixture(referee=self.referee, winner=self.player_a)
        self.client.force_login(self.referee)
        self.assertEqual(self.client.post(reverse("leave-apply"), {
            "fixture_id": fixture.pk, "reason": "与课程时间冲突",
        }).status_code, 302)
        leave = LeaveRequest.objects.get()
        self.client.force_login(self.manager)
        self.assertContains(self.client.get(reverse("leave-workspace")), "与课程时间冲突")
        self.assertEqual(self.post("leave-review", leave, {"action": "approve"}).status_code, 302)
        leave.refresh_from_db()
        fixture.refresh_from_db()
        self.assertEqual(leave.status, LeaveStatus.APPROVED)
        self.assertEqual(fixture.referee, self.referee)
        self.assertEqual(fixture.player_a, self.player_a)
        self.assertEqual(fixture.scheduled_at, self.event.signup_end)
        self.client.force_login(self.staff)
        self.assertContains(self.event_page(), "本场有已批准的请假单")
        url = reverse("fixture-edit", args=[self.event.pk, fixture.pk])
        revision = self.client.get(url).context["form"]["revision"].value()
        new_time = self.event.signup_end + timedelta(hours=1)
        self.assertEqual(self.client.post(url, self.fixture_data(
            player_a=self.player_c.pk, referee=self.reserve.pk, revision=revision,
            scheduled_at=self.local_time(new_time),
        )).status_code, 302)
        fixture.refresh_from_db()
        self.assertEqual((fixture.player_a, fixture.referee, fixture.scheduled_at),
                         (self.player_c, self.reserve, new_time))
        self.assertTrue(fixture.schedule_published)
        self.assertIsNone(fixture.winner)
        audit = AuditLog.objects.get(action="fixture_adjust")
        self.assertIn(f"referee={self.referee.pk}", audit.before_state)
        self.assertIn(f"referee={self.reserve.pk}", audit.after_state)

    def test_stale_edit_does_not_erase_a_claim(self):
        self.enroll(self.player_a, self.player_b)
        fixture = self.fixture()
        url = reverse("fixture-edit", args=[self.event.pk, fixture.pk])
        self.client.force_login(self.staff)
        revision = self.client.get(url).context["form"]["revision"].value()
        referee_client = Client()
        referee_client.force_login(self.referee)
        self.assertEqual(
            referee_client.post(reverse("fixture-claim", args=[fixture.pk]), {"revision": fixture.revision}).status_code,
            200,
        )
        self.assertEqual(self.client.post(url, self.fixture_data(revision=revision)).status_code, 400)
        fixture.refresh_from_db()
        self.assertEqual(fixture.referee, self.referee)

    def test_audit_failure_rolls_back_claim(self):
        self.client.force_login(self.referee)
        fixture = self.fixture()
        with patch("matches.services.record", side_effect=RuntimeError("审计写入失败")):
            with self.assertRaises(RuntimeError):
                self.post("fixture-claim", fixture, {"revision": fixture.revision})
        fixture.refresh_from_db()
        self.assertIsNone(fixture.referee_id)

    def test_security_client_time_cannot_override_signup_window(self):
        self.client.force_login(self.player_a)
        for server_time in (self.event.signup_start - timedelta(seconds=1), self.event.signup_end + timedelta(seconds=1)):
            with patch("matches.services.timezone.now", return_value=server_time):
                self.assertEqual(self.post("tournament-register", self.event, {
                    "now": self.event.signup_start.isoformat(), "signup_end": "2100-01-01",
                }).status_code, 400)
        self.assertFalse(Registration.objects.exists())

    def test_security_player_own_records_and_no_roster(self):
        self.enroll(self.player_a, self.player_b)
        self.client.force_login(self.player_a)
        own_page = self.client.get(reverse("my-registrations"))
        self.assertEqual(list(own_page.context["registrations"].values_list("player_id", flat=True)),
                         [self.player_a.pk])
        self.assertEqual(self.client.get(reverse("tournament-registrations", args=[self.event.pk])).status_code, 404)
        self.client.force_login(self.referee)
        self.assertEqual(self.client.get(reverse("tournament-registrations", args=[self.event.pk])).status_code, 403)

    def test_security_draft_event_schedule_and_result_are_hidden(self):
        draft_event = Tournament.objects.create(
            name="内部赛事代号", signup_start=self.event.signup_start, signup_end=self.event.signup_end,
        )
        draft_fixture = self.fixture(court="内部场地代号", schedule_published=False)
        draft_result = self.fixture(winner=self.player_b)
        self.client.force_login(self.referee)
        self.assertNotContains(self.client.get(reverse("tournament-list")), draft_event.name)
        self.assertEqual(self.client.get(reverse("tournament-detail", args=[draft_event.pk])).status_code, 404)
        self.assertEqual(self.post("fixture-claim", draft_fixture).status_code, 404)
        self.assertNotContains(self.event_page(), "内部场地代号")
        self.assertNotIn(draft_result, self.event_page().context["results"])
        self.assertEqual(list(self.event_page().context["ranking"]), [])

    def test_security_non_staff_cannot_write_staff_actions(self):
        fixture = self.fixture(winner=self.player_a)
        for user in (self.player_a, self.referee):
            self.client.force_login(user)
            for name, obj in (
                ("tournament-edit", self.event),
                ("tournament-publish", self.event), ("fixture-create", self.event),
                ("schedule-publish", fixture), ("result-record", fixture), ("publish-result", fixture),
            ):
                with self.subTest(user=user, endpoint=name):
                    self.assertEqual(self.post(name, obj, {"role": "manager"}).status_code, 403)
        fixture.refresh_from_db()
        self.assertFalse(fixture.result_published)

    def test_security_claim_and_registration_require_exact_role(self):
        fixture = self.fixture()
        for user in (self.staff, self.manager, self.player_a):
            self.client.force_login(user)
            self.assertEqual(self.post("fixture-claim", fixture).status_code, 403)
        for user in (self.staff, self.manager, self.referee):
            self.client.force_login(user)
            self.assertEqual(self.post("tournament-register", self.event).status_code, 403)

    def test_security_target_state_is_rejected_in_record_and_publish(self):
        fixture = self.fixture(winner=self.player_a, scheduled_at=timezone.now() - timedelta(hours=1))
        self.client.force_login(self.staff)
        self.assertEqual(self.post("result-record", fixture, {
            "winner_id": self.player_b.pk, "loser_id": self.player_a.pk, "result_published": "true",
        }).status_code, 400)
        self.assertEqual(self.post("publish-result", fixture, {
            "status": "published", "result_revision": fixture.revision,
        }).status_code, 400)
        fixture.refresh_from_db()
        self.assertEqual(fixture.winner, self.player_a)
        self.assertFalse(fixture.result_published)

    def test_security_csrf_required_for_all_match_mutations(self):
        fixture = self.fixture(winner=self.player_a)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.staff)
        for name, args in (
            ("tournament-create", []), ("tournament-edit", [self.event.pk]),
            ("tournament-publish", [self.event.pk]),
            ("fixture-create", [self.event.pk]), ("schedule-publish", [fixture.pk]),
            ("result-record", [fixture.pk]), ("publish-result", [fixture.pk]),
        ):
            with self.subTest(endpoint=name):
                url = reverse(name, args=args)
                self.assertEqual(client.post(url).status_code, 403)
        client.force_login(self.player_a)
        self.assertEqual(client.post(reverse("tournament-register", args=[self.event.pk])).status_code, 403)
        client.force_login(self.referee)
        self.assertEqual(client.post(reverse("fixture-claim", args=[fixture.pk])).status_code, 403)

    def test_security_http_get_cannot_publish_or_claim(self):
        fixture = self.fixture(winner=self.player_a)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("publish-result", args=[fixture.pk])).status_code, 405)
        self.client.force_login(self.referee)
        self.assertEqual(self.client.get(reverse("fixture-claim", args=[fixture.pk])).status_code, 405)

    def test_security_unauthenticated_cannot_read_publication_pages(self):
        self.assertRedirects(self.event_page(),
                             f"{reverse('login')}?next={reverse('tournament-detail', args=[self.event.pk])}")


class ConcurrentClaimTests(TransactionTestCase):
    def test_two_referees_get_one_success_and_one_conflict(self):
        if connection.vendor == "sqlite" and connection.creation.is_in_memory_db(connection.settings_dict["NAME"]):
            self.skipTest("Use DJANGO_TEST_DB_PATH for concurrent SQLite writers on separate connections")
        now = timezone.now()
        tournament = Tournament.objects.create(
            name="并发认领测试", published=True, signup_start=now - timedelta(days=1),
            signup_end=now + timedelta(days=1),
        )
        users = [
            User.objects.create_user(f"user_{uuid4().hex}", role=role)
            for role in (Role.PLAYER, Role.PLAYER, Role.REFEREE, Role.REFEREE)
        ]
        fixture = Fixture.objects.create(
            tournament=tournament, player_a=users[0], player_b=users[1],
            scheduled_at=now + timedelta(hours=2), court="并发一号场", schedule_published=True,
        )
        clients = [Client(), Client()]
        for client, referee in zip(clients, users[2:]):
            client.force_login(referee)
        gate = Barrier(2)
        url = reverse("fixture-claim", args=[fixture.pk])
        revision = fixture.revision

        def claim(client):
            try:
                gate.wait(timeout=10)
                return client.post(url, {"revision": revision}).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            statuses = list(workers.map(claim, clients))
        self.assertCountEqual(statuses, [200, 409])
        fixture.refresh_from_db()
        self.assertIn(fixture.referee, users[2:])
        self.assertEqual(AuditLog.objects.filter(action="fixture_claim", actor=fixture.referee).count(), 1)
