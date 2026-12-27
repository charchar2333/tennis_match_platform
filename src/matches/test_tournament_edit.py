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
from matches.models import Registration, Tournament
from matches.services import tournament_revision, update_tournament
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

    def test_noop_edit_skips_audit_and_records_target_and_none_note(self):
        res = self.submit(name=self.event.name, format_note=self.event.format_note)
        self.assertRedirects(res, self.detail)
        self.assertFalse(AuditLog.objects.filter(action="tournament_edit").exists())
        updated = update_tournament(
            self.staff, self.event, revision=tournament_revision(self.event),
            name="春季赛修订", event_type=self.event.event_type, format_note=None,
            signup_start=self.event.signup_start, signup_end=self.event.signup_end,
        )
        self.assertEqual(updated.format_note, "")
        log = AuditLog.objects.get(action="tournament_edit")
        self.assertEqual(log.target, f"赛事 #{self.event.pk}")

    def test_stale_draft_publish_rejected_after_edit(self):
        stale_revision = tournament_revision(self.event)
        self.assertContains(self.client.get(self.detail), f'name="revision" value="{stale_revision}"')
        self.assertRedirects(self.submit(name="编辑后名称"), self.detail)
        self.event.refresh_from_db()
        publish_url = reverse("tournament-publish", args=[self.event.pk])
        res = self.client.post(publish_url, {"revision": stale_revision})
        self.assertEqual(res.status_code, 400)
        self.event.refresh_from_db()
        self.assertFalse(self.event.published)
        ok = self.client.post(publish_url, {"revision": tournament_revision(self.event)})
        self.assertEqual(ok.status_code, 200)
        self.event.refresh_from_db()
        self.assertTrue(self.event.published)
        log = AuditLog.objects.get(action="tournament_publish")
        self.assertEqual(log.target, f"赛事 #{self.event.pk}")

    def test_microsecond_past_signup_end_allows_non_time_edit(self):
        now = timezone.now()
        past_event = Tournament.objects.create(
            name="已截止历史赛",
            published=True,
            signup_start=(now - timedelta(days=3)).replace(microsecond=123456),
            signup_end=(now - timedelta(hours=1)).replace(microsecond=654321),
        )
        Registration.objects.create(tournament=past_event, player=self.player)
        edit_url = reverse("tournament-edit", args=[past_event.pk])
        detail_url = reverse("tournament-detail", args=[past_event.pk])
        res = self.client.post(edit_url, {
            "name": "已截止历史赛（更名）",
            "format_note": "三盘两胜",
            "signup_start": timezone.localtime(past_event.signup_start).strftime("%Y-%m-%dT%H:%M:%S"),
            "signup_end": timezone.localtime(past_event.signup_end).strftime("%Y-%m-%dT%H:%M:%S"),
            "revision": tournament_revision(past_event),
        })
        self.assertRedirects(res, detail_url)
        past_event.refresh_from_db()
        self.assertEqual(past_event.name, "已截止历史赛（更名）")
        self.assertEqual(past_event.signup_end.microsecond, 0)

    def test_csrf_required_on_edit(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.staff)
        self.assertEqual(csrf_client.post(self.url, {"name": "无CSRF"}).status_code, 403)


class ConcurrentTournamentEditTests(TransactionTestCase):
    def _skip_if_in_memory_sqlite(self):
        if connection.vendor == "sqlite" and connection.creation.is_in_memory_db(connection.settings_dict["NAME"]):
            self.skipTest("Use DJANGO_TEST_DB_PATH for concurrent SQLite writers on separate connections")

    def test_concurrent_registrations_no_sqlite_lock_error(self):
        self._skip_if_in_memory_sqlite()
        now = timezone.now().replace(microsecond=0)
        event = Tournament.objects.create(
            name="并发报名赛", published=True,
            signup_start=now - timedelta(hours=1), signup_end=now + timedelta(hours=2),
        )
        players = [User.objects.create_user(f"reg_p_{uuid4().hex}", role=Role.PLAYER) for _ in range(2)]
        clients = [Client(), Client()]
        for client, player in zip(clients, players):
            client.force_login(player)
        gate = Barrier(2)
        url = reverse("tournament-register", args=[event.pk])

        def do_register(client):
            try:
                gate.wait(timeout=10)
                return client.post(url).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(do_register, clients))
        self.assertEqual(statuses, [200, 200])
        self.assertEqual(Registration.objects.filter(tournament=event).count(), 2)

    def test_concurrent_edit_and_registration_serialized(self):
        self._skip_if_in_memory_sqlite()
        now = timezone.now().replace(microsecond=0)
        orig_start = now - timedelta(hours=1)
        orig_end = now + timedelta(hours=2)
        event = Tournament.objects.create(
            name="并发编辑与报名赛", published=True,
            signup_start=orig_start, signup_end=orig_end,
        )
        staff = User.objects.create_user(f"staff_{uuid4().hex}", role=Role.STAFF)
        player = User.objects.create_user(f"player_{uuid4().hex}", role=Role.PLAYER)
        staff_client, player_client = Client(), Client()
        staff_client.force_login(staff)
        player_client.force_login(player)
        edit_url = reverse("tournament-edit", args=[event.pk])
        reg_url = reverse("tournament-register", args=[event.pk])
        rev = tournament_revision(event)
        later_start = (now + timedelta(minutes=30)).isoformat()
        gate = Barrier(2)

        def run_edit():
            try:
                gate.wait(timeout=10)
                return staff_client.post(edit_url, {
                    "name": event.name,
                    "format_note": "",
                    "signup_start": later_start,
                    "signup_end": orig_end.isoformat(),
                    "revision": rev,
                }).status_code
            finally:
                connections.close_all()

        def run_reg():
            try:
                gate.wait(timeout=10)
                return player_client.post(reg_url).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_edit = pool.submit(run_edit)
            f_reg = pool.submit(run_reg)
            edit_status, reg_status = f_edit.result(), f_reg.result()
        self.assertIn((edit_status, reg_status), {(302, 400), (400, 200)})
        event.refresh_from_db()
        if Registration.objects.filter(tournament=event, player=player).exists():
            self.assertEqual(event.signup_start, orig_start)
        else:
            self.assertEqual(event.signup_start, now + timedelta(minutes=30))

    def test_concurrent_two_edits_one_wins_one_stale(self):
        self._skip_if_in_memory_sqlite()
        now = timezone.now().replace(microsecond=0)
        event = Tournament.objects.create(
            name="并发双编辑赛", published=False,
            signup_start=now - timedelta(hours=1), signup_end=now + timedelta(hours=2),
        )
        staffs = [User.objects.create_user(f"ed_s_{uuid4().hex}", role=Role.STAFF) for _ in range(2)]
        clients = [Client(), Client()]
        for client, staff in zip(clients, staffs):
            client.force_login(staff)
        url = reverse("tournament-edit", args=[event.pk])
        rev = tournament_revision(event)
        gate = Barrier(2)

        def do_edit(pair):
            idx, client = pair
            try:
                gate.wait(timeout=10)
                return client.post(url, {
                    "name": f"并发改名-{idx}",
                    "format_note": "",
                    "signup_start": event.signup_start.isoformat(),
                    "signup_end": event.signup_end.isoformat(),
                    "revision": rev,
                }).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(do_edit, enumerate(clients)))
        self.assertCountEqual(statuses, [302, 400])
        self.assertEqual(AuditLog.objects.filter(action="tournament_edit").count(), 1)
