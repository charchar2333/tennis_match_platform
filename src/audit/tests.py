"""审计不可删除，模板默认转义，CSRF 与 CSP 生效。主责：荣欣欣。"""
from datetime import datetime, timezone
from unittest.mock import patch

from django.template import engines
from django.test import Client, TestCase
from django.urls import reverse

from audit.models import AuditLog
from audit.services import record
from org.models import Role, User


class AuditAndBaselineTests(TestCase):
    def test_record_cannot_be_deleted_or_updated(self):
        log = record(actor=None, action="login_failure", ip="127.0.0.1", after="nobody")
        with self.assertRaises(PermissionError):
            log.delete()
        with self.assertRaises(PermissionError):
            AuditLog.objects.filter(pk=log.pk).delete()
        with self.assertRaises(PermissionError):
            AuditLog.objects.filter(pk=log.pk).update(action="tampered")
        log.action = "changed"
        with self.assertRaises(PermissionError):
            log.save()
        with self.assertRaises(PermissionError):
            AuditLog.objects.bulk_create(
                [log], update_conflicts=True, update_fields=["action"], unique_fields=["id"],
            )
        self.assertTrue(AuditLog.objects.filter(pk=log.pk, action="login_failure").exists())

    def test_template_autoescape_is_on(self):
        html = engines["django"].from_string("{{ body }}").render(
            {"body": "<script>alert(1)</script>"}
        )
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)

    def test_login_page_sends_csp_and_rejects_missing_csrf(self):
        response = self.client.get("/accounts/login/")
        self.assertIn("Content-Security-Policy", response)
        self.assertIn("default-src 'self'", response["Content-Security-Policy"])
        client = Client(enforce_csrf_checks=True)
        rejected = client.post("/accounts/login/", {"username": "a", "password": "b"})
        self.assertEqual(rejected.status_code, 403)


class AuditLogViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = User.objects.create_user("log_manager", role=Role.MANAGER)
        cls.staff = User.objects.create_user("log_staff", role=Role.STAFF)

    def test_requires_manager_and_allows_read_only_methods(self):
        url = reverse("audit-log")
        record(actor=self.manager, action="test_action", ip="192.0.2.10")
        self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}")

        for role in (Role.STAFF, Role.REFEREE, Role.PLAYER):
            with self.subTest(role=role):
                user = User.objects.create_user(f"log_{role}_viewer", role=role)
                self.client.force_login(user)
                self.assertNotContains(self.client.get(reverse("home")), url)
                self.assertNotContains(self.client.get(url), "192.0.2.10", status_code=403)

        self.client.force_login(self.manager)
        self.assertContains(self.client.get(reverse("home")), url)
        response = self.client.get(url)
        self.assertContains(response, "192.0.2.10")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(self.client.post(url).status_code, 405)
        self.assertEqual(AuditLog.objects.count(), 1)

    def test_registration_target_and_action_label(self):
        self.client.force_login(self.manager)
        record(action="account_register", target="用户 #42")
        record(action="custom_action", target="其他对象")
        response = self.client.get(reverse("audit-log"), {"action": "account_register"})
        self.assertContains(response, "注册选手账号")
        self.assertContains(response, "用户 #42")
        self.assertContains(response, "custom_action")
        self.assertNotContains(response, "其他对象")

    def test_combines_date_actor_and_action_filters(self):
        with patch("django.utils.timezone.now", return_value=datetime(2026, 12, 10, 16, tzinfo=timezone.utc)):
            approval = record(
                actor=self.manager, action="leave_decide", ip="192.0.2.10", before="pending", after="approved",
            )
            record(actor=self.staff, action="leave_decide")
            record(actor=self.manager, action="result_publish")
        with patch("django.utils.timezone.now", return_value=datetime(2026, 12, 11, 16, tzinfo=timezone.utc)):
            record(actor=self.manager, action="leave_decide")

        self.client.force_login(self.manager)
        url = reverse("audit-log")
        response = self.client.get(url, {
            "start": "2026-12-11",
            "end": "2026-12-11",
            "actor": "LOG_MANAGER",
            "action": "leave_decide",
        })
        self.assertEqual(list(response.context["page_obj"]), [approval])
        self.assertContains(response, "pending")
        self.assertContains(response, "approved")
        self.assertContains(response, "192.0.2.10")
        invalid = self.client.get(url, {"start": "2026-12-12", "end": "2026-12-11"})
        self.assertContains(invalid, "结束日期必须等于或晚于起始日期", status_code=400)
        self.assertNotContains(invalid, "192.0.2.10", status_code=400)

    def test_pagination_preserves_filters(self):
        AuditLog.objects.bulk_create([AuditLog(action="login_success") for _ in range(51)])
        record(action="logout")
        self.client.force_login(self.manager)
        url = reverse("audit-log")
        response = self.client.get(url, {"action": "login_success"})
        self.assertEqual(len(response.context["page_obj"]), 50)
        self.assertContains(response, "?action=login_success&amp;page=2")
        next_page = self.client.get(url, {"action": "login_success", "page": 2})
        self.assertEqual(len(next_page.context["page_obj"]), 1)
