"""网球赛事助手、单打排赛草案与调赛建议模块开发自测（UC-18~20、离线可用性及 R01~R06）。主责：周启泰。"""
from datetime import date, timedelta
import json
from unittest.mock import Mock, patch

from django.core.exceptions import PermissionDenied
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from assistant.llm import LLMGatewayError
from assistant.models import AIAssistantLog, AIWorkflowDraft
from assistant.tools import tool_leave_reason_template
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

    def test_mixed_knowledge_question_only_sends_public_topic(self):
        handler = Mock(return_value="网球单打基本知识")
        private_markers = ("qa-private@example.invalid", "13800000000", "QA_PRIVATE_NAME", "QA_PRIVATE_SECRET")
        questions = (
            f"网球单打规则怎么理解？联系邮箱 {private_markers[0]}",
            f"我叫{private_markers[2]}，电话{private_markers[1]}，抢七规则是什么？",
            f"网球发球规则是什么？密码 {private_markers[3]}",
            f"网球单打比赛规则是什么？我的邮箱 {private_markers[0]}",
        )
        with override_settings(AI_ONLINE_ENABLED=True, AI_PUBLIC_QA_HANDLER=handler):
            for question in questions:
                reply = ask_tennis_assistant(self.players[0], question)
                self.assertEqual(reply["engine_mode"], "online_llm")
                outbound = json.dumps(handler.call_args.args[0], ensure_ascii=False)
                self.assertIn("规则", outbound)
                for marker in private_markers:
                    self.assertNotIn(marker, outbound)
                    self.assertNotIn(marker, reply["log"].prompt_preview + reply["log"].response_text)
            self.assertEqual(handler.call_count, len(questions))

            # 科普类白名单主题（如网球起源）同样只外发预定义主题，不透传私人联系方式
            origin_reply = ask_tennis_assistant(
                self.players[0], f"网球起源于什么时候？我的邮箱 {private_markers[0]}"
            )
            self.assertEqual(origin_reply["engine_mode"], "online_llm")
            origin_outbound = json.dumps(handler.call_args.args[0], ensure_ascii=False)
            self.assertIn("起源", origin_outbound)
            self.assertNotIn(private_markers[0], origin_outbound)
            self.assertNotIn(private_markers[0], origin_reply["log"].prompt_preview)

    def test_unknown_and_business_questions_stay_local_without_private_history(self):
        handler = Mock(return_value="不应调用")
        with override_settings(AI_ONLINE_ENABLED=True, AI_PUBLIC_QA_HANDLER=handler):
            for question in (
                "我的下一场比赛是什么？抢七规则是什么？QA_PRIVATE_FREE_TEXT",
                "我的请假批了吗？发球规则是什么？QA_PRIVATE_FREE_TEXT",
                "我想请一天假，发球擦网需要重发吗？QA_PRIVATE_FREE_TEXT",
                "QA_PRIVATE_FREE_TEXT 未分类文本",
            ):
                reply = ask_tennis_assistant(self.players[0], question)
                self.assertNotEqual(reply["engine_mode"], "online_llm")
                self.assertNotIn("QA_PRIVATE_FREE_TEXT", reply["log"].prompt_preview + reply["log"].response_text)
        handler.assert_not_called()

    def test_single_fixture_requires_date_or_fixture_before_leave_draft(self):
        fixture = Fixture.objects.create(
            tournament=self.event, player_a=self.players[0], player_b=self.players[1],
            referee=self.ref_1, scheduled_at=timezone.localtime(self.start_at).replace(hour=14),
            court="确认场", schedule_published=True,
        )
        for user in (self.players[0], self.ref_1):
            for text in ("帮我起草请假文案", "下午帮我起草请假文案", f"第{fixture.pk}节要上课，帮我起草请假文案"):
                reply = tool_leave_reason_template(user, text)
                self.assertFalse(reply["eligible"])
                self.assertIn("确认", reply["message"])
            date_text = timezone.localtime(fixture.scheduled_at).strftime("%Y年%m月%d日")
            for text in (f"帮我起草第{fixture.pk}场请假文案", f"帮我起草场次编号：{fixture.pk}的请假文案", f"帮我起草{date_text}的请假文案"):
                self.assertTrue(tool_leave_reason_template(user, text)["eligible"])
        self.assertFalse(LeaveRequest.objects.exists())

    def test_schedule_drafts_are_independent_and_owner_or_manager_only(self):
        self._enroll(4)
        other = self._user("other_staff", Role.STAFF)
        params = {"pairing_mode": "round_robin", "start_time": self.start_at,
                  "courts_text": "一号场, 二号场", "interval_minutes": 60, "assign_referees": False}
        first = generate_schedule_draft(self.staff, self.event, params)
        second = generate_schedule_draft(other, self.event, params)
        first.refresh_from_db()
        self.assertEqual(first.status, AIWorkflowDraft.Status.PENDING)
        url = reverse("assistant-schedule-workflow", args=[self.event.pk])
        self.client.force_login(other)
        self.assertEqual(self.client.get(url).context["pending_draft"].pk, second.pk)
        self.assertEqual(self.client.get(url, {"draft": first.pk}).status_code, 404)
        for route in ("assistant-draft-apply", "assistant-draft-discard"):
            self.assertEqual(self.client.post(reverse(route, args=[first.pk]), {"selected_indices": [0]}).status_code, 404)
        with self.assertRaises(PermissionDenied):
            apply_workflow_draft(other, first, [0], {})
        with self.assertRaises(PermissionDenied):
            discard_workflow_draft(other, first, {})
        self.client.force_login(self.manager)
        for draft in (first, second):
            page = self.client.get(url, {"draft": draft.pk})
            self.assertEqual(page.context["pending_draft"].pk, draft.pk)
        self.assertEqual(self.client.post(reverse("assistant-draft-apply", args=[first.pk]),
                                         {"selected_indices": [0], "revision": first.source_revision}).status_code, 302)
        first.refresh_from_db()
        self.assertEqual(first.status, AIWorkflowDraft.Status.APPLIED)
        with self.assertRaises(WorkflowError):
            apply_workflow_draft(other, second, [0], {"revision": second.source_revision})
        self.assertEqual(Fixture.objects.filter(tournament=self.event).count(), 1)

    def test_reassignment_drafts_are_independent_and_owner_or_manager_only(self):
        self._enroll(4)
        other = self._user("second_workflow_staff", Role.STAFF)
        fixture = Fixture.objects.create(tournament=self.event, player_a=self.players[0], player_b=self.players[1],
                                         referee=self.ref_1, scheduled_at=self.start_at, court="一号场", schedule_published=True)
        LeaveRequest.objects.create(applicant=self.ref_1, fixture=fixture, reason="虚构课程冲突", status=LeaveStatus.APPROVED)
        first = generate_reassignment_draft(self.staff, fixture)
        second = generate_reassignment_draft(other, fixture)
        replacement = generate_reassignment_draft(other, fixture)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.status, AIWorkflowDraft.Status.PENDING)
        self.assertEqual(second.status, AIWorkflowDraft.Status.DISCARDED)
        url = reverse("assistant-reassignment-workflow", args=[fixture.pk])
        self.client.force_login(other)
        self.assertEqual(self.client.get(url).context["pending_draft"].pk, replacement.pk)
        self.assertEqual(self.client.get(url, {"draft": first.pk}).status_code, 404)
        self.assertEqual(self.client.post(reverse("assistant-draft-discard", args=[first.pk])).status_code, 404)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(url, {"draft": first.pk}).context["pending_draft"].pk, first.pk)
        self.assertEqual(self.client.post(reverse("assistant-draft-discard", args=[first.pk])).status_code, 302)
        first.refresh_from_db()
        replacement.refresh_from_db()
        self.assertEqual(first.status, AIWorkflowDraft.Status.DISCARDED)
        self.assertEqual(replacement.status, AIWorkflowDraft.Status.PENDING)

    def test_anthropic_env_adapter_formats_request_parses_text_and_falls_back(self):
        env = {
            "ANTHROPIC_BASE_URL": "https://api.example.invalid/apps/anthropic/",
            "ANTHROPIC_AUTH_TOKEN": "test-dummy-token",
            "ANTHROPIC_MODEL": "demo-model",
        }
        fake_response_body = json.dumps(
            {
                "content": [
                    {"type": "thinking", "thinking": "内部思考不应输出"},
                    {"type": "text", "text": "网球单打抢七通常先得 7 分且至少领先 2 分获胜。"},
                ]
            },
            ensure_ascii=False,
        ).encode("utf-8")

        captured = {}

        class FakeResponse:
            status = 200

            def read(self):
                return fake_response_body

        class FakeHTTPSConnection:
            def __init__(self, host, port=443, timeout=0, context=None):
                captured["host"] = host
                captured["port"] = port
                captured["timeout"] = timeout

            def request(self, method, path, body=None, headers=None):
                captured["method"] = method
                captured["path"] = path
                captured["headers"] = {k.lower(): v for k, v in (headers or {}).items()}
                captured["body"] = json.loads(body.decode("utf-8"))

            def getresponse(self):
                return FakeResponse()

            def close(self):
                captured["closed"] = True

        with patch.dict("os.environ", env, clear=False), override_settings(
            AI_ONLINE_ENABLED=True, AI_PUBLIC_QA_HANDLER=None
        ):
            with patch("assistant.llm.http_client.HTTPSConnection", FakeHTTPSConnection):
                reply = ask_tennis_assistant(self.players[0], "网球单打抢七怎么算分？")
                self.assertEqual(reply["engine_mode"], "online_llm")
                self.assertIn("在线网球解答", reply["mode_label"])
                self.assertIn("7 分", reply["answer"])
                self.assertNotIn("内部思考", reply["answer"])
                self.assertEqual(captured["host"], "api.example.invalid")
                self.assertEqual(captured["port"], 443)
                self.assertEqual(captured["path"], "/apps/anthropic/v1/messages")
                self.assertEqual(captured["headers"]["anthropic-version"], "2023-06-01")
                self.assertEqual(captured["headers"]["x-api-key"], "test-dummy-token")
                self.assertEqual(captured["headers"]["authorization"], "Bearer test-dummy-token")
                self.assertIn("system", captured["body"])
                self.assertTrue(all(m["role"] != "system" for m in captured["body"]["messages"]))
                self.assertGreaterEqual(captured["body"]["max_tokens"], 2048)
                self.assertTrue(captured["closed"])

            AIAssistantLog.objects.filter(user=self.players[0]).delete()
            with patch(
                "assistant.llm.http_client.HTTPSConnection",
                side_effect=OSError("network unreachable"),
            ):
                fallback = ask_tennis_assistant(self.players[0], "网球单打抢七怎么算分？")
                self.assertEqual(fallback["engine_mode"], "local_fallback")
                self.assertIn("本地结果", fallback["mode_label"])
                self.assertIn("抢七", fallback["answer"])

        # 非 HTTPS 协议地址必须被拒绝并自动回退本地指南
        AIAssistantLog.objects.filter(user=self.players[0]).delete()
        with patch.dict(
            "os.environ", {**env, "ANTHROPIC_BASE_URL": "http://insecure.example.invalid/apps/anthropic"}, clear=False
        ), override_settings(AI_ONLINE_ENABLED=True, AI_PUBLIC_QA_HANDLER=None):
            rejected = ask_tennis_assistant(self.players[0], "网球单打抢七怎么算分？")
            self.assertEqual(rejected["engine_mode"], "local_fallback")
            self.assertIn("本地结果", rejected["mode_label"])

    def test_single_round_matching_avoids_unnecessary_byes_uc19(self):
        # 四人 A/B/C/D 报名，仅 C-D 已交手 -> 应优先安排满员 2 场（如 A-C, B-D），不得因先选 A-B 导致 C/D 轮空
        self._enroll(4)
        p_a, p_b, p_c, p_d = self.players[:4]
        Fixture.objects.create(
            tournament=self.event,
            player_a=p_c,
            player_b=p_d,
            court="历史场",
            scheduled_at=self.now - timedelta(hours=2),
            schedule_published=True,
        )
        draft = generate_schedule_draft(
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
        self.assertEqual(len(draft.proposals_json), 2)
        self.assertEqual(draft.meta_json["bye_players"], [])
        pair_sets = [frozenset((m["player_a_id"], m["player_b_id"])) for m in draft.proposals_json]
        self.assertNotIn(frozenset((p_c.pk, p_d.pk)), pair_sets)
        covered_ids = {pid for pair in pair_sets for pid in pair}
        self.assertEqual(covered_ids, {p_a.pk, p_b.pk, p_c.pk, p_d.pk})

        # 6 人非二分奇环缩花场景（剩余可用边为五元环+双尾：必须触发 blossom 缩花才能达到最大匹配 3 场 0 轮空）
        from assistant.workflows import _maximum_single_round_matching
        ids = [1, 2, 3, 4, 5, 6]
        allowed = {frozenset(e) for e in ((1, 2), (2, 3), (3, 4), (4, 5), (5, 1), (1, 6), (3, 6))}
        all_edges = {frozenset((ids[i], ids[j])) for i in range(6) for j in range(i + 1, 6)}
        existing = all_edges - allowed
        matched = _maximum_single_round_matching(ids, existing)
        self.assertEqual(len(matched), 3)
        self.assertEqual({p for pair in matched for p in pair}, set(ids))
        for a, b in matched:
            self.assertNotIn(frozenset((a, b)), existing)

    def test_editing_format_note_to_forbid_substitute_invalidates_reassignment_draft(self):
        from matches.services import tournament_revision, update_tournament

        self._enroll(3)
        fixture = Fixture.objects.create(
            tournament=self.event,
            player_a=self.players[0],
            player_b=self.players[1],
            referee=self.ref_1,
            scheduled_at=self.start_at,
            court="一号场",
            schedule_published=True,
        )
        LeaveRequest.objects.create(
            applicant=self.players[0],
            fixture=fixture,
            reason="虚构课程冲突",
            status=LeaveStatus.APPROVED,
        )
        draft = generate_reassignment_draft(self.staff, fixture, allow_player_substitute=True)
        swap_idx = next(
            idx for idx, p in enumerate(draft.proposals_json) if p.get("strategy") == "swap_player"
        )
        update_tournament(
            self.staff,
            self.event,
            revision=tournament_revision(self.event),
            name=self.event.name,
            event_type=self.event.event_type,
            format_note="一盘 6 局抢七，禁止替补",
            signup_start=self.event.signup_start,
            signup_end=self.event.signup_end,
        )
        with self.assertRaises(WorkflowError):
            apply_workflow_draft(
                self.staff,
                draft,
                [swap_idx],
                {"revision": draft.source_revision},
            )
        draft.refresh_from_db()
        self.assertEqual(draft.status, AIWorkflowDraft.Status.DISCARDED)
        fixture.refresh_from_db()
        self.assertEqual(fixture.player_a_id, self.players[0].pk)
