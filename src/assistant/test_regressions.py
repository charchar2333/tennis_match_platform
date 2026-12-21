"""跨角色、跨页面的赛程一致性和助手回答检查。"""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from assistant.models import AIAssistantLog
from assistant.tools import tool_leave_reason_template, tool_personal_schedule, tool_visible_tournaments
from assistant.workflows import (
    WorkflowError, apply_workflow_draft, ask_campus_assistant,
    generate_reassignment_draft, generate_schedule_draft,
)
from leave.models import LeaveRequest, LeaveStatus
from matches.models import Fixture, Registration, Tournament
from matches.services import MatchError, claim_fixture, publish_schedule, save_fixture
from org.models import Role, User


@override_settings(AI_API_KEY="")
class ScheduleRegressionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create(username="staff", role=Role.STAFF)
        cls.other = User.objects.create(username="manager", role=Role.MANAGER)
        cls.ref, cls.alt = [User.objects.create(username=f"ref{i}", role=Role.REFEREE) for i in range(2)]
        cls.a, cls.b, cls.c, cls.d = [User.objects.create(username=f"p{i}", role=Role.PLAYER) for i in range(4)]
        today = timezone.localtime().replace(hour=14, minute=0, second=0, microsecond=0)
        cls.at = today + timedelta(days=11-today.weekday())  # next week's Friday
        cls.event = Tournament.objects.create(name="校内赛", published=True,
            signup_start=today-timedelta(days=1), signup_end=today+timedelta(days=2))
        for user in (cls.a, cls.b, cls.c, cls.d):
            Registration.objects.create(player=user, tournament=cls.event)

    def fixture(self, **changes):
        data = dict(tournament=self.event, player_a=self.a, player_b=self.b, referee=self.ref,
                    scheduled_at=self.at, court="一号场", schedule_published=True)
        return Fixture.objects.create(**{**data, **changes})

    def approve(self, game, applicant):
        return LeaveRequest.objects.create(fixture=game, applicant=applicant, status=LeaveStatus.APPROVED,
                                           reason="私人事项")

    def test_reload_does_not_refresh_old_proposal(self):
        game = self.fixture()
        self.approve(game, self.ref)
        draft = generate_reassignment_draft(self.staff, game)
        save_fixture(self.other, self.event, player_a=self.a, player_b=self.b, referee=self.ref,
                     scheduled_at=self.at+timedelta(hours=1), court="五号场", fixture=game)
        self.client.force_login(self.staff)
        page = self.client.get(f"/assistant/fixtures/{game.pk}/reassign/")
        self.assertIsNone(page.context["pending_draft"])
        for payload in ({}, {"revision": game.revision}, {"revision": draft.source_revision}):
            with self.assertRaises(WorkflowError):
                apply_workflow_draft(self.staff, draft, [0], payload)
        game.refresh_from_db()
        self.assertEqual((game.court, game.scheduled_at), ("五号场", self.at+timedelta(hours=1)))

    def test_new_approved_leave_invalidates_draft(self):
        game = self.fixture()
        self.approve(game, self.ref)
        draft = generate_reassignment_draft(self.staff, game)
        self.approve(game, self.b)
        with self.assertRaises(WorkflowError):
            apply_workflow_draft(self.staff, draft, [0], {})

    def test_simultaneous_player_referee_absence_and_history(self):
        game = self.fixture()
        self.approve(game, self.a)
        self.approve(game, self.ref)
        draft = generate_reassignment_draft(self.staff, game)
        for proposal in draft.proposals_json:
            self.assertNotEqual(proposal["referee_id"], self.ref.pk)
            if proposal["strategy"] == "swap_player":
                self.assertNotIn(self.a.pk, (proposal["player_a_id"], proposal["player_b_id"]))
        apply_workflow_draft(self.staff, draft, [0], {})
        game.refresh_from_db()
        self.assertEqual(game.referee_id, self.alt.pk)
        self.assertNotEqual(game.player_a_id, self.a.pk)
        self.assertFalse(tool_personal_schedule(self.other)["reassignment_needed"])
        self.assertEqual(LeaveRequest.objects.count(), 2)
        with self.assertRaises(WorkflowError):
            generate_reassignment_draft(self.staff, game)

    def test_both_players_absent_shift_and_clear(self):
        game = self.fixture()
        for person in (self.a, self.b):
            self.approve(game, person)
        draft = generate_reassignment_draft(self.staff, game)
        self.assertEqual([p["strategy"] for p in draft.proposals_json], ["reschedule_match"])
        apply_workflow_draft(self.staff, draft, [0], {})
        game.refresh_from_db()
        self.assertGreater(game.scheduled_at, self.at)
        self.assertFalse(tool_personal_schedule(self.staff)["reassignment_needed"])

    def test_batch_conflict_rolls_back_all_choices(self):
        draft = generate_schedule_draft(self.staff, self.event, dict(
            start_time=self.at, interval_minutes=60, courts_text="一号场", assign_referees=False))
        item = draft.proposals_json[1]
        self.fixture(player_a_id=item["player_b_id"], player_b_id=item["player_a_id"],
                     scheduled_at=self.at+timedelta(hours=1))
        with self.assertRaises(WorkflowError):
            apply_workflow_draft(self.staff, draft, [0, 1], {})
        draft.refresh_from_db()
        self.assertEqual(draft.status, "pending")
        self.assertEqual(Fixture.objects.count(), 1)

    def test_court_player_referee_and_publication(self):
        self.fixture()
        for a, ref, court in ((self.a, self.alt, "二号场"), (self.c, self.ref, "二号场"),
                              (self.c, self.alt, "一号场")):
            with self.assertRaises(MatchError):
                save_fixture(self.other, self.event, player_a=a, player_b=self.d,
                             scheduled_at=self.at, court=court, referee=ref)
        other = self.fixture(schedule_published=False)
        with self.assertRaises(MatchError):
            publish_schedule(self.staff, other)
        other.refresh_from_db()
        self.assertFalse(other.schedule_published)

    def test_spacing_is_preserved_after_draft_confirmation(self):
        draft = generate_schedule_draft(self.staff, self.event, dict(
            start_time=self.at, interval_minutes=60, courts_text="一号场", assign_referees=False))
        apply_workflow_draft(self.staff, draft, [0], {})
        params = dict(player_a=self.c, player_b=self.d, court="一号场", referee=None)
        with self.assertRaises(MatchError):
            save_fixture(self.staff, self.event, **params, scheduled_at=self.at+timedelta(minutes=59))
        save_fixture(self.staff, self.event, **params, scheduled_at=self.at+timedelta(minutes=60))

    def test_earlier_manual_booking_invalidates_draft_after_refresh(self):
        draft = generate_schedule_draft(self.staff, self.event, dict(
            start_time=self.at, interval_minutes=60, courts_text="一号场", assign_referees=False))
        self.fixture(player_a=self.c, player_b=self.d, scheduled_at=self.at+timedelta(minutes=30))
        with self.assertRaises(MatchError):
            # Explicitly verify the save-time overlap check independently of the draw.
            save_fixture(self.staff, self.event, player_a=self.a, player_b=self.b,
                         scheduled_at=self.at, court="一号场", referee=None, interval_minutes=60)
        with self.assertRaises(WorkflowError):
            apply_workflow_draft(self.staff, draft, [0], {})

    def test_referee_cannot_claim_two_simultaneous_games(self):
        self.fixture()
        other = self.fixture(player_a=self.c, player_b=self.d, court="二号场", referee=None)
        with self.assertRaises(MatchError):
            claim_fixture(self.ref, other)
        other.refresh_from_db()
        self.assertIsNone(other.referee)
        claim_fixture(self.alt, other)

    def test_changed_score_same_winner_requires_review(self):
        self.client.force_login(self.staff)
        game = self.fixture(winner=self.a, score_summary="6-4")
        page = self.client.get(f"/matches/{self.event.pk}/")
        self.assertContains(page, f'name="result_revision" value="{game.revision}"')
        Fixture.objects.filter(pk=game.pk).update(score_summary="6-2")
        url = f"/matches/fixtures/{game.pk}/publish/"
        for data in ({}, {"result_revision": game.revision}):
            self.assertEqual(self.client.post(url, {"winner_id": self.a.pk, **data}).status_code, 400)
        self.assertEqual(self.client.post(f"/matches/fixtures/{game.pk}/result/", {
            "revision": game.revision, "winner_id": self.a.pk, "loser_id": self.b.pk,
            "score_summary": "6-1"}).status_code, 400)
        game.refresh_from_db()
        self.assertFalse(game.result_published)
        self.assertEqual(game.score_summary, "6-2")
        self.assertEqual(self.client.post(url, {"result_revision": game.revision}).status_code, 200)

    def test_future_before_limit_for_both_roles(self):
        game = self.fixture()
        for i in range(12):
            for user, key in ((self.a, "fixtures"), (self.ref, "assigned")):
                self.assertEqual([row["id"] for row in tool_personal_schedule(user)[key]], [game.pk])
            self.fixture(result_published=True, scheduled_at=timezone.now()-timedelta(days=i+1))
        self.approve(game, self.ref)
        self.assertIn("待调整", tool_personal_schedule(self.ref)["assigned"][0]["status"])

    def test_no_fake_player_capacity(self):
        event = tool_visible_tournaments(self.a)["items"][0]
        self.assertNotIn("vacancies", event)
        self.assertNotIn("unassigned_referee_matches", event)
        with patch("assistant.workflows.is_live_llm_configured", return_value=True), patch(
            "assistant.workflows.call_chat_completion", return_value="剩余名额为零"):
            reply = ask_campus_assistant(self.a, "目前有哪些开放报名的校园赛事？")
        self.assertNotIn("名额", reply["answer"])
        self.assertIn(self.event.name, reply["answer"])

    def test_leave_requires_matching_day_and_unique_game(self):
        self.fixture()
        question = "帮我起草周六下午考试的请假说明"
        self.assertFalse(tool_leave_reason_template(self.a, question)["eligible"])
        sat = self.fixture(scheduled_at=self.at+timedelta(days=1))
        reply = tool_leave_reason_template(self.a, question)
        self.assertEqual(reply["fixture"]["id"], sat.pk)
        self.assertNotIn("帮我起草", reply["draft_text"])
        self.fixture(scheduled_at=self.at+timedelta(days=1, hours=2))
        self.assertIn("指定", tool_leave_reason_template(self.a, question)["message"])
        self.assertTrue(tool_leave_reason_template(self.a, question+f" 第{sat.pk}场")["eligible"])

    def test_leave_query_private_and_status_not_draft(self):
        game = self.fixture()
        self.approve(game, self.a)
        with patch("assistant.workflows.is_live_llm_configured", return_value=True), patch(
                "assistant.workflows.call_chat_completion") as call:
            reply = ask_campus_assistant(self.a, "我的请假批了吗？")
            self.assertIn("已批准", reply["answer"])
            self.assertNotIn("草稿", reply["answer"])
            ask_campus_assistant(self.a, "帮我起草周五体检请假说明")
            call.assert_not_called()
        self.assertFalse(AIAssistantLog.objects.filter(prompt_preview__contains="体检").exists())
        self.assertFalse(AIAssistantLog.objects.filter(response_text__contains="体检").exists())
