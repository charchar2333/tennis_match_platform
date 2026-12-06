"""审计不可删除，模板默认转义，CSRF 与 CSP 生效。主责：荣欣欣。"""
from django.template import engines
from django.test import Client, TestCase

from audit.models import AuditLog
from audit.services import record


class AuditAndBaselineTests(TestCase):
    def test_record_cannot_be_deleted_or_updated(self):
        log = record(actor=None, action="login_failure", ip="127.0.0.1", after="nobody")
        with self.assertRaises(PermissionError):
            log.delete()
        with self.assertRaises(PermissionError):
            AuditLog.objects.filter(pk=log.pk).delete()
        with self.assertRaises(PermissionError):
            AuditLog.objects.filter(pk=log.pk).update(action="tampered")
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
