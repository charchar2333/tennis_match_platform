"""登录锁定、统一提示、口令规则与哈希。主责：李哲。"""
from datetime import timedelta

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from accounts.models import LoginLock
from accounts.services import GENERIC_FAILURE, LOCKED_MESSAGE
from audit.models import AuditLog
from org.models import User


class LoginPolicyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("li", password="correct12")

    def test_unknown_user_and_bad_password_share_one_message(self):
        missing = self.client.post(
            "/accounts/login/",
            {"username": "no-such-user", "password": "whatever1"},
        )
        wrong = self.client.post(
            "/accounts/login/",
            {"username": "li", "password": "wrongpass1"},
        )
        self.assertContains(missing, GENERIC_FAILURE)
        self.assertContains(wrong, GENERIC_FAILURE)
        self.assertNotContains(missing, "用户不存在")
        self.assertNotContains(wrong, "口令错误")
        self.assertEqual(
            missing.content.count(GENERIC_FAILURE.encode()),
            wrong.content.count(GENERIC_FAILURE.encode()),
        )

    def test_username_echo_is_escaped(self):
        response = self.client.post(
            "/accounts/login/",
            {"username": "<script>alert(1)</script>", "password": "badpass1"},
        )
        self.assertContains(response, "&lt;script&gt;")
        self.assertNotContains(response, "<script>alert", html=False)

    def test_fifth_failure_locks_for_ten_minutes(self):
        for _ in range(5):
            self.client.post(
                "/accounts/login/",
                {"username": "li", "password": "wrongpass1"},
            )
        locked = self.client.post(
            "/accounts/login/",
            {"username": "li", "password": "correct12"},
        )
        self.assertContains(locked, LOCKED_MESSAGE)
        self.assertNotIn("_auth_user_id", self.client.session)
        lock = LoginLock.objects.get(user=self.user)
        remaining = (lock.locked_until - timezone.now()).total_seconds()
        self.assertAlmostEqual(remaining, timedelta(minutes=10).total_seconds(), delta=5)
        self.assertGreaterEqual(
            AuditLog.objects.filter(action="login_failure", ip="127.0.0.1").count(),
            5,
        )

    def test_login_succeeds_after_lock_expires(self):
        LoginLock.objects.create(
            user=self.user,
            failed_count=5,
            locked_until=timezone.now() - timedelta(minutes=1),
        )
        response = self.client.post(
            "/accounts/login/",
            {"username": "li", "password": "correct12"},
        )
        self.assertRedirects(response, "/")
        self.user.refresh_from_db()
        self.assertTrue(self.user.password.startswith("pbkdf2_sha256$"))
        self.assertNotIn("correct12", self.user.password)
        self.assertFalse(self.user.check_password(self.user.password))

    def test_password_rules(self):
        with self.assertRaises(ValidationError):
            validate_password("short1")
        with self.assertRaises(ValidationError):
            validate_password("12345678")
        with self.assertRaises(ValidationError):
            validate_password("abcdefgh")
        validate_password("abcd1234")
