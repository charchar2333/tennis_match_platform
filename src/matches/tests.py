"""报名范围、报名时段、赛制说明、比分确认（R04）与排赛/缺席冲突复核（R02、R03）。主责：周启泰。"""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from assistant.tools import tool_personal_schedule, tool_visible_tournaments
from audit.models import AuditLog
from leave.models import LeaveRequest, LeaveStatus
from matches.catalog import catalog
from matches.models import Fixture, Registration, Tournament
from matches.ranking import standings
from matches.services import (
    MatchError,
    RegistrationError,
    claim_fixture,
    publish_result,
    record_result,
    register_player,
    save_fixture,
)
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
            scheduled_at=timezone.now() - timedelta(hours=1),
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
        other_court_game.refresh_from_db()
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

    def test_unstarted_fixture_blocks_result_record_and_publish(self):
        future_start = (timezone.now() + timedelta(days=1)).replace(microsecond=0)
        fixture = Fixture.objects.create(
            tournament=self.open_event,
            player_a=self.player,
            player_b=self.other,
            scheduled_at=future_start,
            court="一号场",
            schedule_published=True,
        )
        self.client.force_login(self.staff)
        detail = self.client.get(reverse("tournament-detail", args=[self.open_event.pk]))
        self.assertContains(detail, "未到开赛时间")
        self.assertNotContains(detail, reverse("result-record", args=[fixture.pk]))

        get_form = self.client.get(reverse("result-record", args=[fixture.pk]))
        self.assertContains(get_form, "尚未到达开赛时间")

        rec_resp = self.client.post(
            reverse("result-record", args=[fixture.pk]),
            {"winner_id": self.player.pk, "loser_id": self.other.pk, "score_summary": "6–4"},
        )
        self.assertEqual(rec_resp.status_code, 400)
        self.assertContains(rec_resp, "尚未到达开赛时间", status_code=400)
        fixture.refresh_from_db()
        self.assertIsNone(fixture.winner_id)
        self.assertFalse(AuditLog.objects.filter(action="result_record").exists())

        # 即使存在预置胜者，未开赛也不得发布赛果或计入积分榜
        Fixture.objects.filter(pk=fixture.pk).update(winner=self.player, score_summary="6–4")
        fixture.refresh_from_db()
        pub_resp = self.client.post(
            reverse("publish-result", args=[fixture.pk]),
            {"winner_id": self.player.pk, "result_revision": fixture.revision},
        )
        self.assertEqual(pub_resp.status_code, 400)
        fixture.refresh_from_db()
        self.assertFalse(fixture.result_published)
        self.assertEqual(list(standings(Fixture.objects.filter(tournament=self.open_event, result_published=True))), [])
        self.assertFalse(AuditLog.objects.filter(action="result_publish").exists())

        # 开赛后允许登记并发布赛果；同时验证恰好开赛时刻（== now）允许、无开赛时间（None）拒绝
        no_time = Fixture.objects.create(
            tournament=self.open_event,
            player_a=self.third,
            player_b=self.fourth,
            scheduled_at=None,
            court="二号场",
            schedule_published=True,
        )
        with self.assertRaises(MatchError):
            record_result(self.staff, no_time, self.third, self.fourth, {}, "127.0.0.1")

        exact_now = timezone.now().replace(microsecond=0)
        Fixture.objects.filter(pk=fixture.pk).update(scheduled_at=exact_now, winner=None, score_summary="")
        fixture.refresh_from_db()
        with patch("matches.services.timezone.now", return_value=exact_now):
            record_result(self.staff, fixture, self.player, self.other, {}, "127.0.0.1", score_summary="6–4")
            fixture.refresh_from_db()
            publish_result(self.staff, fixture, self.player, {}, "127.0.0.1")
        fixture.refresh_from_db()
        self.assertTrue(fixture.result_published)

    def test_stale_page_cannot_publish_or_claim_modified_fixture(self):
        for p in (self.player, self.other):
            Registration.objects.create(tournament=self.open_event, player=p)
        start = (timezone.now() + timedelta(days=2)).replace(microsecond=0)
        fixture = save_fixture(
            self.staff, self.open_event,
            player_a=self.player, player_b=self.other, referee=None,
            court="1号场", scheduled_at=start,
        )
        stale_pub_rev = fixture.revision

        # 另一人改到 2 号场后，旧页面携带旧版本或缺失版本均不得发布
        save_fixture(
            self.staff, self.open_event,
            player_a=self.player, player_b=self.other, referee=None,
            court="2号场", scheduled_at=start, fixture=fixture,
        )
        self.client.force_login(self.staff)
        for payload in ({"revision": stale_pub_rev}, {}):
            resp = self.client.post(reverse("schedule-publish", args=[fixture.pk]), payload)
            self.assertEqual(resp.status_code, 400)
        fixture.refresh_from_db()
        self.assertFalse(fixture.schedule_published)
        self.assertFalse(AuditLog.objects.filter(action="schedule_publish").exists())

        # 用最新版本号发布成功
        ok_pub = self.client.post(
            reverse("schedule-publish", args=[fixture.pk]),
            {"revision": fixture.revision},
        )
        self.assertEqual(ok_pub.status_code, 200)
        fixture.refresh_from_db()
        self.assertTrue(fixture.schedule_published)
        stale_claim_rev = fixture.revision

        # 裁判看到 2 号场，随后工作人员改到 3 号场 -> 旧页认领必须被拒，无占位与成功审计
        save_fixture(
            self.staff, self.open_event,
            player_a=self.player, player_b=self.other, referee=None,
            court="3号场", scheduled_at=start, fixture=fixture,
        )
        self.client.force_login(self.referee)
        for payload in ({"revision": stale_claim_rev}, {}):
            resp = self.client.post(reverse("fixture-claim", args=[fixture.pk]), payload)
            self.assertEqual(resp.status_code, 409)
        fixture.refresh_from_db()
        self.assertIsNone(fixture.referee_id)
        self.assertFalse(AuditLog.objects.filter(action="fixture_claim").exists())

        # 刷新获取最新版本后认领成功
        ok_claim = self.client.post(
            reverse("fixture-claim", args=[fixture.pk]),
            {"revision": fixture.revision},
        )
        self.assertEqual(ok_claim.status_code, 200)
        fixture.refresh_from_db()
        self.assertEqual(fixture.referee, self.referee)
        self.assertEqual(AuditLog.objects.filter(action="fixture_claim").count(), 1)

        # 服务层直接调用（不显式传 expected_revision）传入旧内存对象也必须拦截
        stale_draft = save_fixture(
            self.staff, self.open_event,
            player_a=self.player, player_b=self.other, referee=None,
            court="A场", scheduled_at=start + timedelta(hours=3),
        )
        stale_copy = Fixture.objects.get(pk=stale_draft.pk)
        save_fixture(
            self.staff, self.open_event,
            player_a=self.player, player_b=self.other, referee=None,
            court="B场", scheduled_at=start + timedelta(hours=4), fixture=stale_draft,
        )
        from matches.services import publish_schedule
        with self.assertRaises(MatchError):
            publish_schedule(self.staff, stale_copy)
        stale_draft.refresh_from_db()
        self.assertFalse(stale_draft.schedule_published)

    def test_claimable_consistency_across_catalog_detail_assistant_and_claim(self):
        anchor = timezone.now().replace(microsecond=0)
        fixture = Fixture.objects.create(
            tournament=self.open_event,
            player_a=self.player,
            player_b=self.other,
            referee=None,
            court="中心场",
            scheduled_at=anchor,
            schedule_published=True,
            result_published=False,
        )
        self.client.force_login(self.referee)

        # 开赛前、开赛时刻均可认领；开赛后不可认领
        for check_now, expect_claimable in (
            (anchor - timedelta(minutes=10), True),
            (anchor, True),
            (anchor + timedelta(minutes=1), False),
        ):
            with self.subTest(check_now=check_now, expect_claimable=expect_claimable):
                with patch("matches.models.timezone.now", return_value=check_now), \
                     patch("matches.catalog.timezone.now", return_value=check_now), \
                     patch("matches.views.timezone.now", return_value=check_now), \
                     patch("matches.services.timezone.now", return_value=check_now), \
                     patch("assistant.tools.timezone.now", return_value=check_now):
                    cat_row = catalog(self.referee).get(pk=self.open_event.pk)
                    self.assertEqual(cat_row.vacancies, 1 if expect_claimable else 0)

                    detail = self.client.get(reverse("tournament-detail", args=[self.open_event.pk]))
                    has_btn = reverse("fixture-claim", args=[fixture.pk]) in detail.content.decode("utf-8")
                    self.assertEqual(has_btn, expect_claimable)

                    asst_sched = tool_personal_schedule(self.referee)
                    self.assertEqual(len(asst_sched["vacant"]), 1 if expect_claimable else 0)
                    asst_events = tool_visible_tournaments(self.referee, asking_claim=True)
                    self.assertEqual(len(asst_events["claimable_fixtures"]), 1 if expect_claimable else 0)

                    if not expect_claimable:
                        post_resp = self.client.post(
                            reverse("fixture-claim", args=[fixture.pk]),
                            {"revision": fixture.revision},
                        )
                        self.assertEqual(post_resp.status_code, 409)

        # 开赛时刻实际认领成功后，各入口全部清零
        with patch("matches.models.timezone.now", return_value=anchor), \
             patch("matches.catalog.timezone.now", return_value=anchor), \
             patch("matches.views.timezone.now", return_value=anchor), \
             patch("matches.services.timezone.now", return_value=anchor), \
             patch("assistant.tools.timezone.now", return_value=anchor):
            ok_resp = self.client.post(
                reverse("fixture-claim", args=[fixture.pk]),
                {"revision": fixture.revision},
            )
            self.assertEqual(ok_resp.status_code, 200)
            self.assertEqual(catalog(self.referee).get(pk=self.open_event.pk).vacancies, 0)
            detail = self.client.get(reverse("tournament-detail", args=[self.open_event.pk]))
            self.assertNotIn(reverse("fixture-claim", args=[fixture.pk]), detail.content.decode("utf-8"))
            self.assertEqual(len(tool_personal_schedule(self.referee)["vacant"]), 0)

        # 存在已获批选手请假的空缺场次，四处入口均应一致判定为不可认领
        leave_game = Fixture.objects.create(
            tournament=self.open_event,
            player_a=self.third,
            player_b=self.fourth,
            referee=None,
            court="二号场",
            scheduled_at=anchor + timedelta(hours=3),
            schedule_published=True,
            result_published=False,
        )
        LeaveRequest.objects.create(
            applicant=self.third,
            fixture=leave_game,
            reason="临时有事",
            status=LeaveStatus.APPROVED,
            original_start=leave_game.scheduled_at,
            original_role=Role.PLAYER,
        )
        self.assertEqual(catalog(self.referee).get(pk=self.open_event.pk).vacancies, 0)
        detail_lv = self.client.get(reverse("tournament-detail", args=[self.open_event.pk]))
        self.assertNotIn(reverse("fixture-claim", args=[leave_game.pk]), detail_lv.content.decode("utf-8"))
        self.assertContains(detail_lv, "待调赛")
        asst_ev = tool_visible_tournaments(self.referee, asking_claim=True)
        self.assertEqual(asst_ev["claimable_fixtures"], [])
        self.assertEqual(asst_ev["items"][0]["unassigned_referee_matches"], 0)
        self.assertEqual(tool_personal_schedule(self.referee)["vacant"], [])
        self.assertEqual(
            self.client.post(
                reverse("fixture-claim", args=[leave_game.pk]),
                {"revision": leave_game.revision},
            ).status_code,
            409,
        )

    def test_result_publish_audit_records_target_winner_and_score_across_matches(self):
        past = timezone.now() - timedelta(hours=2)
        f1 = Fixture.objects.create(
            tournament=self.open_event, player_a=self.player, player_b=self.other,
            scheduled_at=past, court="一号场", schedule_published=True,
            winner=self.player, score_summary="6–4, 6–2",
        )
        f2 = Fixture.objects.create(
            tournament=self.open_event, player_a=self.third, player_b=self.fourth,
            scheduled_at=past + timedelta(minutes=10), court="二号场", schedule_published=True,
            winner=self.fourth, score_summary="7–6, 6–3",
        )
        publish_result(self.staff, f1, self.player, {}, "127.0.0.1")
        publish_result(self.staff, f2, self.fourth, {}, "127.0.0.1")
        logs = list(AuditLog.objects.filter(action="result_publish", actor=self.staff).order_by("pk"))
        self.assertEqual(len(logs), 2)
        self.assertEqual(logs[0].target, f"场次 #{f1.pk}")
        self.assertEqual(logs[0].before_state, "unpublished")
        self.assertEqual(logs[0].after_state, f"published fixture={f1.pk} winner={self.player.pk} score=6–4, 6–2")
        self.assertEqual(logs[1].target, f"场次 #{f2.pk}")
        self.assertEqual(logs[1].before_state, "unpublished")
        self.assertEqual(logs[1].after_state, f"published fixture={f2.pk} winner={self.fourth.pk} score=7–6, 6–3")

        # 空比分时 after_state 不应残留多余空格或 score=
        f3 = Fixture.objects.create(
            tournament=self.open_event, player_a=self.player, player_b=self.third,
            scheduled_at=past + timedelta(minutes=20), court="三号场", schedule_published=True,
            winner=self.third, score_summary="",
        )
        publish_result(self.staff, f3, self.third, {}, "127.0.0.1")
        log3 = AuditLog.objects.filter(action="result_publish", target=f"场次 #{f3.pk}").get()
        self.assertEqual(log3.after_state, f"published fixture={f3.pk} winner={self.third.pk}")
