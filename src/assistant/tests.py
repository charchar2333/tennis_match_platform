"""网球赛事助手、单打排赛草案与调赛建议模块开发自测（UC-18~20、离线可用性及 R01~R06）。主责：周启泰。"""
from datetime import date, timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from assistant.llm import LLMGatewayError
from assistant.models import AIAssistantLog, AIWorkflowDraft
from assistant.workflows import (
    WorkflowError,
    apply_workflow_draft,
    ask_tennis_assistant,
    discard_workflow_draft,
    generate_reassignment_draft,
    generate_schedule_draft,
)
from guide.models import GuideCategory, GuideEntry
from leave.models import LeaveRequest, LeaveStatus
from matches.models import Fixture, Registration, Tournament
from matches.services import save_fixture
from org.models import Role, User, WorkGroup


class TennisAssistantDeveloperTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.start_at = (self.now + timedelta(days=3)).replace(hour=14, minute=0)
        self.group = WorkGroup.objects.create(name="网球社测试组")
        self.staff = self._user("club_staff", Role.STAFF)
        self.manager = self._user("club_mgr", Role.MANAGER)
        self.ref_1 = self._user("ref_one", Role.REFEREE)
        self.ref_2 = self._user("ref_two", Role.REFEREE)
        self.players = [self._user(f"p_{idx}", Role.PLAYER) for idx in range(1, 7)]
        self.event = Tournament.objects.create(
            name="校网球社单打积分赛",
            format_note="一盘 6 局抢七制",
            signup_start=self.now - timedelta(days=1),
            signup_end=self.now + timedelta(days=2),
            published=True,
        )
        GuideEntry.objects.create(
            category=GuideCategory.RULES,
            title="网球单打计分与抢七规则",
            content="一盘 6 局，6–6 进入 7 分制抢七决胜。",
            source_note="网球社核实规程",
            verified_date=date.today(),
            is_verified=True,
            open_hours="未核实开放时间 00:00",
            contact_info="未核实电话 12345",
            contact_verified=False,
            updated_by=self.staff,
        )

    def _user(self, username, role):
        return User.objects.create_user(username, password="Password123", role=role, work_group=self.group)

    def _enroll(self, count):
        for player in self.players[:count]:
            Registration.objects.get_or_create(tournament=self.event, player=player)

    def test_schedule_draft_four_players_partial_save_odd_bye_six_cap_and_discard_uc19(self):
        self._enroll(4)
        draft4 = generate_schedule_draft(
            self.staff,
            self.event,
            {
                "pairing_mode": "round_robin",
                "start_time": self.start_at,
                "courts_text": "一号场, 二号场",
                "interval_minutes": 60,
                "assign_referees": True,
            },
        )
        self.assertEqual(len(draft4.proposals_json), 6)
        pairs = {frozenset((m["player_a_id"], m["player_b_id"])) for m in draft4.proposals_json}
        self.assertEqual(len(pairs), 6)

        outcome = apply_workflow_draft(
            self.staff, draft4, [0, 1], {"revision": draft4.source_revision}
        )
        self.assertEqual(outcome["count"], 2)
        self.assertEqual(Fixture.objects.filter(tournament=self.event, schedule_published=False).count(), 2)
        self.client.force_login(self.players[0])
        detail = self.client.get(reverse("tournament-detail", args=[self.event.pk]))
        self.assertEqual(list(detail.context["schedule"]), [])

        Fixture.objects.all().delete()
        self._enroll(5)
        draft5 = generate_schedule_draft(
            self.staff,
            self.event,
            {
                "pairing_mode": "single_round",
                "start_time": self.start_at,
                "courts_text": "一号场, 二号场",
                "interval_minutes": 60,
                "assign_referees": False,
            },
        )
        self.assertEqual(len(draft5.proposals_json), 2)
        self.assertEqual(len(draft5.meta_json["bye_players"]), 1)
        self.assertIn("轮空", draft5.summary)
        discard_workflow_draft(self.staff, draft5, {})
        self.assertEqual(Fixture.objects.count(), 0)

        self._enroll(6)
        draft6 = generate_schedule_draft(
            self.staff,
            self.event,
            {
                "pairing_mode": "round_robin",
                "start_time": self.start_at,
                "courts_text": "一号场, 二号场, 三号场",
                "interval_minutes": 60,
                "assign_referees": True,
            },
        )
        self.assertEqual(len(draft6.proposals_json), 12)
        self.assertEqual(draft6.meta_json["remaining_pairs_count"], 3)
        self.assertIn("尚余 3 组对阵", draft6.summary)

    def test_concurrent_change_invalidates_schedule_and_reassignment_drafts_r01(self):
        self._enroll(4)
        draft = generate_schedule_draft(
            self.staff,
            self.event,
            {
                "pairing_mode": "round_robin",
                "start_time": self.start_at,
                "courts_text": "一号场, 二号场",
                "interval_minutes": 60,
                "assign_referees": False,
            },
        )
        other_game = save_fixture(
            self.manager,
            self.event,
            player_a=self.players[2],
            player_b=self.players[3],
            referee=None,
            court="三号场",
            scheduled_at=self.start_at + timedelta(days=1),
        )
        self.client.force_login(self.staff)
        refreshed = self.client.get(reverse("assistant-schedule-workflow", args=[self.event.pk]))
        self.assertIsNone(refreshed.context["pending_draft"])
        self.assertContains(refreshed, "失效")
        with self.assertRaises(WorkflowError):
            apply_workflow_draft(self.staff, draft, [0], {"revision": draft.source_revision})
        self.assertTrue(Fixture.objects.filter(pk=other_game.pk).exists())
        self.assertEqual(Fixture.objects.count(), 1)

        Fixture.objects.filter(pk=other_game.pk).update(referee=self.ref_1, schedule_published=True)
        other_game.refresh_from_db()
        LeaveRequest.objects.create(
            applicant=self.ref_1, fixture=other_game, reason="课程冲突", status=LeaveStatus.APPROVED
        )
        re_draft = generate_reassignment_draft(self.staff, other_game)
        LeaveRequest.objects.create(
            applicant=self.players[2], fixture=other_game, reason="时间冲突", status=LeaveStatus.APPROVED
        )
        re_page = self.client.get(reverse("assistant-reassignment-workflow", args=[other_game.pk]))
        self.assertIsNone(re_page.context["pending_draft"])
        with self.assertRaises(WorkflowError):
            apply_workflow_draft(self.staff, re_draft, [0], {"revision": re_draft.source_revision})

    def test_batch_conflict_rolls_back_all_fixtures_r03(self):
        self._enroll(4)
        draft = generate_schedule_draft(
            self.staff,
            self.event,
            {
                "pairing_mode": "round_robin",
                "start_time": self.start_at,
                "courts_text": "一号场, 二号场",
                "interval_minutes": 60,
                "assign_referees": False,
            },
        )
        tampered = list(draft.proposals_json)
        tampered[1] = {
            **tampered[1],
            "court": tampered[0]["court"],
            "scheduled_at": tampered[0]["scheduled_at"],
        }
        AIWorkflowDraft.objects.filter(pk=draft.pk).update(proposals_json=tampered)
        draft.refresh_from_db()
        with self.assertRaises(WorkflowError):
            apply_workflow_draft(self.staff, draft, [0, 1], {"revision": draft.source_revision})
        self.assertEqual(Fixture.objects.filter(tournament=self.event).count(), 0)

    def test_reassignment_priority_and_recorded_result_guard_uc20_r02(self):
        self._enroll(4)
        game = save_fixture(
            self.staff,
            self.event,
            player_a=self.players[0],
            player_b=self.players[1],
            referee=self.ref_1,
            court="一号场",
            scheduled_at=self.start_at,
            interval_minutes=60,
        )
        Fixture.objects.filter(pk=game.pk).update(schedule_published=True)
        game.refresh_from_db()

        LeaveRequest.objects.create(
            applicant=self.players[0], fixture=game, reason="冲突1", status=LeaveStatus.APPROVED
        )
        LeaveRequest.objects.create(
            applicant=self.ref_1, fixture=game, reason="冲突2", status=LeaveStatus.APPROVED
        )
        draft = generate_reassignment_draft(self.staff, game, allow_player_substitute=True)
        self.assertEqual(draft.proposals_json[0]["strategy"], "reschedule_match")
        for opt in draft.proposals_json:
            if opt["scheduled_at"] == timezone.localtime(self.start_at).strftime("%Y-%m-%dT%H:%M:%S"):
                self.assertNotIn(self.players[0].pk, (opt["player_a_id"], opt["player_b_id"]))
                self.assertNotEqual(opt["referee_id"], self.ref_1.pk)

        Fixture.objects.filter(pk=game.pk).update(winner=self.players[0])
        game.refresh_from_db()
        with self.assertRaises(WorkflowError):
            generate_reassignment_draft(self.staff, game)

    def test_future_matches_not_crowded_out_by_past_matches_r05(self):
        self._enroll(4)
        for idx in range(12):
            Fixture.objects.create(
                tournament=self.event,
                player_a=self.players[0],
                player_b=self.players[1],
                referee=self.ref_1,
                court="历史场",
                scheduled_at=self.now - timedelta(days=idx + 1),
                schedule_published=True,
                result_published=True,
                winner=self.players[0],
            )
        upcoming = Fixture.objects.create(
            tournament=self.event,
            player_a=self.players[0],
            player_b=self.players[1],
            referee=self.ref_1,
            court="未来中心球场",
            scheduled_at=self.now + timedelta(days=2),
            schedule_published=True,
        )
        player_reply = ask_tennis_assistant(self.players[0], "我的下一场比赛在什么时候？")
        ref_reply = ask_tennis_assistant(self.ref_1, "查看我的下一场执裁安排")
        self.assertIn(f"#{upcoming.pk}", player_reply["answer"])
        self.assertIn("未来中心球场", player_reply["answer"])
        self.assertIn(f"#{upcoming.pk}", ref_reply["answer"])
        self.assertIn("未来中心球场", ref_reply["answer"])

    def test_closed_signup_with_referee_vacancy_never_fakes_player_quota_r06(self):
        closed_ev = Tournament.objects.create(
            name="已截止报名但缺裁判赛",
            signup_start=self.now - timedelta(days=4),
            signup_end=self.now - timedelta(hours=2),
            published=True,
        )
        vacant_game = Fixture.objects.create(
            tournament=closed_ev,
            player_a=self.players[0],
            player_b=self.players[1],
            referee=None,
            court="东区二号场",
            scheduled_at=self.now + timedelta(days=1),
            schedule_published=True,
        )
        signup_ans = ask_tennis_assistant(self.players[2], "已截止报名但缺裁判赛还能报名吗？还有多少名额？")
        self.assertIn("报名已截止", signup_ans["answer"])
        self.assertIn("未设置选手人数上限", signup_ans["answer"])

        claim_ans = ask_tennis_assistant(self.ref_1, "有哪些主裁空缺场次可以认领？")
        self.assertIn(f"#{vacant_game.pk}", claim_ans["answer"])
        self.assertIn("选手报名已截止", claim_ans["answer"])
        self.assertIn("主裁岗位空缺", claim_ans["answer"])

    def test_offline_default_and_configured_handler_fallback_uc18(self):
        # 默认离线运行仍可正常问答，且当外部配置处理器异常时明确回退为“本地结果”
        local_reply = ask_tennis_assistant(self.players[1], "网球单打抢七规则是什么？")
        self.assertIn("本地", local_reply["mode_label"])
        self.assertIn("抢七", local_reply["answer"])
        self.assertNotIn("12345", local_reply["answer"])

        def failing_handler(*args, **kwargs):
            raise RuntimeError("outbound disabled")

        AIAssistantLog.objects.filter(user=self.players[1]).delete()
        with override_settings(AI_ONLINE_ENABLED=True, AI_PUBLIC_QA_HANDLER=failing_handler):
            fallback = ask_tennis_assistant(self.players[1], "网球单打抢七规则是什么？")
            self.assertIn("本地结果", fallback["mode_label"])
            self.assertIn("抢七", fallback["answer"])
