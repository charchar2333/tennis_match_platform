"""登录锁定、统一提示、口令规则与修改口令。主责：李哲。"""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core import mail
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import CampusRegistration, LoginLock
from accounts.services import GENERIC_FAILURE, LOCKED_MESSAGE, PasswordChangeError, change_password
from audit.models import AuditLog
from org.models import Role, User


class RegistrationTests(TestCase):
    def setUp(self):
        self.url = reverse("register")
        self.data = {"username": "new_player", "password1": "Court1234", "password2": "Court1234",
                     "email": "player@sjtu.edu.cn", "code": "012345"}

    def send(self, address=None, code=12345):
        with patch("accounts.verification.secrets.randbelow", return_value=code):
            return self.client.post(self.url, {"action": "send_code", "email": address or self.data["email"]},
                                    HTTP_ACCEPT="application/json")

    def test_registration_login_and_audit(self):
        for name in ("home", "login"):
            self.assertContains(self.client.get(reverse(name)), self.url)
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(mail.outbox[0].to, [self.data["email"]])
        self.assertIn(self.data["code"], mail.outbox[0].body)
        response = self.client.post(self.url, {
            **self.data, "role": "manager", "is_staff": "1", "is_superuser": "1", "work_group": "1",
        }, follow=True)
        self.assertContains(response, "选手账号已创建")
        user = User.objects.get(username="new_player")
        self.assertEqual(user.role, Role.PLAYER)
        self.assertFalse(user.is_staff or user.is_superuser)
        self.assertIsNone(user.work_group_id)
        self.assertTrue(user.check_password(self.data["password1"]))
        log = AuditLog.objects.get(action="account_register", actor=user)
        self.assertEqual(log.target, f"用户 #{user.pk}")
        self.assertEqual(log.ip, "127.0.0.1")
        self.assertEqual(user.email, self.data["email"])
        self.assertEqual(user.campus_registration.digest, "")
        login = self.client.post(reverse("login"), {"username": user.email.upper(), "password": self.data["password1"]})
        self.assertRedirects(login, reverse("home"))
        self.assertRedirects(self.client.get(self.url), reverse("home"))

    def test_display_name_is_normalized_and_login_requires_verified_email(self):
        username = "球员Ａ１２"
        self.data["email"] = "student@alumni.sjtu.edu.cn"
        self.send()
        self.assertRedirects(self.client.post(self.url, {**self.data, "username": username}), reverse("login"))
        user = User.objects.get(username="球员A12")
        response = self.client.post(reverse("login"), {"username": username, "password": self.data["password1"]})
        self.assertContains(response, GENERIC_FAILURE)
        response = self.client.post(reverse("login"), {"username": user.email, "password": self.data["password1"]})
        self.assertRedirects(response, reverse("home"))
        self.assertEqual(self.client.session["_auth_user_id"], str(user.pk))
        self.client.post(self.url, {**self.data, "username": "another"})
        self.assertEqual(User.objects.count(), 1)

    def test_rejects_duplicate_weak_or_mismatched_input(self):
        User.objects.create_user("existing")
        for changes in ({"username": "EXISTING"}, {"username": "a@sjtu.edu.cn"}, {"password2": "Different9"},
                        {"password1": "short1", "password2": "short1"},
                        {"password1": "abcdefgh", "password2": "abcdefgh"}):
            with self.subTest(fields=list(changes)):
                response = self.client.post(self.url, {**self.data, **changes})
                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.context["form"].errors)
                self.assertNotContains(response, self.data["password1"], status_code=400)
        self.assertEqual(User.objects.count(), 1)
        self.assertFalse(AuditLog.objects.exists())

    def test_registration_requires_csrf_and_rolls_back_on_audit_failure(self):
        client = Client(enforce_csrf_checks=True)
        self.assertContains(client.get(self.url), "csrfmiddlewaretoken")
        self.assertEqual(client.post(self.url, self.data).status_code, 403)
        self.assertEqual(client.post(self.url, {"action": "send_code", "email": self.data["email"]}).status_code, 403)
        self.send()
        with patch("accounts.views.record", side_effect=RuntimeError("audit unavailable")):
            with self.assertRaises(RuntimeError):
                self.client.post(self.url, self.data)
        self.assertFalse(User.objects.exists())
        self.assertRedirects(self.client.post(self.url, self.data), reverse("login"))

    def test_domains_and_no_bypass(self):
        for address in ("x@qq.com", "x@sjtu.edu.cn.example.com", "x@lab.sjtu.edu.cn", "x@y@sjtu.edu.cn"):
            self.assertEqual(self.send(address).status_code, 400)
            self.assertEqual(self.client.post(self.url, {**self.data, "email": address}).status_code, 400)
        self.assertEqual(self.client.post(self.url, self.data).status_code, 400)
        self.assertFalse(mail.outbox)
        self.assertFalse(User.objects.exists())

    def test_throttle_binding_replacement_and_replay(self):
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(self.send(self.data["email"].upper()).status_code, 429)
        self.assertEqual(len(mail.outbox), 1)
        wrong = self.client.post(self.url, {**self.data, "email": "other@sjtu.edu.cn"})
        self.assertEqual(wrong.status_code, 400)
        CampusRegistration.objects.update(sent_at=timezone.now() - timedelta(seconds=61))
        self.assertEqual(self.send(code=234567).status_code, 200)
        self.assertEqual(self.client.post(self.url, self.data).status_code, 400)
        self.data["code"] = "234567"
        self.assertRedirects(self.client.post(self.url, self.data), reverse("login"))
        self.send()
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(self.client.post(self.url, {**self.data, "username": "replay"}).status_code, 400)
        self.assertEqual(User.objects.count(), 1)

    def test_attempt_limit_expiry_and_privacy(self):
        self.send()
        self.assertNotEqual(CampusRegistration.objects.get().digest, self.data["code"])
        for _ in range(5):
            r = self.client.post(self.url, {**self.data, "code": "999999"})
            self.assertNotContains(r, "999999", status_code=400)
        self.assertEqual(self.client.post(self.url, self.data).status_code, 400)
        CampusRegistration.objects.update(attempts=0, sent_at=timezone.now() - timedelta(minutes=5))
        self.assertEqual(self.client.post(self.url, self.data).status_code, 400)
        self.assertFalse(User.objects.exists())
        for log in AuditLog.objects.all():
            for secret in (self.data["email"], self.data["code"], "999999"):
                self.assertNotIn(secret, str(log.target) + log.before_state + log.after_state)

    def test_delivery_failure_allows_retry(self):
        with patch("accounts.verification.send_mail", side_effect=OSError):
            self.assertEqual(self.send().status_code, 503)
        self.assertFalse(CampusRegistration.objects.exists())
        self.assertEqual(self.send().status_code, 200)

    def test_smtp_requires_configuration(self):
        with self.settings(EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend", EMAIL_HOST=""):
            self.assertEqual(self.send().status_code, 503)
        self.assertFalse(CampusRegistration.objects.exists())

    def test_limit_by_sender_ip(self):
        for index in range(10):
            self.assertEqual(self.send(f"test{index}@sjtu.edu.cn").status_code, 200)
        self.assertEqual(self.send().status_code, 429)
        self.assertEqual(len(mail.outbox), 10)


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

    def test_unknown_inactive_and_unusable_accounts_perform_password_hash(self):
        inactive = User.objects.create_user("inactive", password="Correct123", is_active=False)
        unusable = User.objects.create_user("unusable")
        for username in ("missing", inactive.username, unusable.username):
            with self.subTest(username=username), patch("accounts.services.make_password", wraps=make_password) as dummy_hash:
                response = self.client.post("/accounts/login/", {"username": username, "password": "Synthetic123"})
                self.assertContains(response, GENERIC_FAILURE)
                self.assertNotIn("_auth_user_id", self.client.session)
                dummy_hash.assert_called_once_with("Synthetic123")

    def test_login_preserves_local_destination_and_rejects_external_urls(self):
        url = reverse("login")
        destination = reverse("password-change")
        page = self.client.get(url, {"next": destination})
        self.assertContains(page, f'name="next" value="{destination}"')
        self.assertIn("no-store", page.headers["Cache-Control"])
        self.assertEqual(self.client.put(url).status_code, 405)
        credentials = {"username": "li", "password": "correct12"}
        for target in (destination, "//example.com", "https://example.com", "/\\example.com"):
            with self.subTest(target=target):
                response = Client().post(url, {**credentials, "next": target})
                self.assertRedirects(response, destination if target == destination else reverse("home"))

    def test_failed_login_keeps_unverified_input_out_of_audit(self):
        for username in ("unverified_name", "a" * 151):
            response = self.client.post(reverse("login"), {"username": username, "password": "testPass123"})
            self.assertContains(response, GENERIC_FAILURE)
            if len(username) > 150:
                self.assertNotContains(response, username)
            log = AuditLog.objects.filter(action="login_failure").latest("pk")
            self.assertIsNone(log.actor)
            self.assertNotIn(username, log.after_state)
            self.assertNotIn("testPass123", log.after_state)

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


class PasswordChangeTests(TestCase):
    def setUp(self):
        self.url = reverse("password-change")
        self.users = {
            role: User.objects.create_user(f"pw_{role}", password="OldPass123", role=role)
            for role in Role.values
        }

    def test_anonymous_redirects_to_login(self):
        self.assertRedirects(self.client.get(self.url), f"{reverse('login')}?next={self.url}")
        self.assertRedirects(
            self.client.post(
                self.url,
                {
                    "old_password": "OldPass123",
                    "new_password": "NewPass456",
                    "confirm_password": "NewPass456",
                },
            ),
            f"{reverse('login')}?next={self.url}",
        )

    def test_all_four_roles_can_change_password_and_keep_session(self):
        for role, user in self.users.items():
            with self.subTest(role=role):
                client = Client()
                login_resp = client.post(
                    reverse("login"),
                    {"username": user.username, "password": "OldPass123"},
                )
                self.assertRedirects(login_resp, reverse("home"))

                get_resp = client.get(self.url)
                self.assertEqual(get_resp.status_code, 200)
                self.assertIn("no-store", get_resp.headers["Cache-Control"])

                new_secret = f"NewPass9{role}"
                post_resp = client.post(
                    self.url,
                    {
                        "old_password": "OldPass123",
                        "new_password": new_secret,
                        "confirm_password": new_secret,
                    },
                )
                self.assertRedirects(post_resp, reverse("home"))

                user.refresh_from_db()
                self.assertTrue(user.password.startswith("pbkdf2_sha256$"))
                self.assertTrue(user.check_password(new_secret))
                self.assertFalse(user.check_password("OldPass123"))

                # Session remains valid after update_session_auth_hash
                self.assertEqual(client.get(self.url).status_code, 200)

                # Audit log exists and never stores plaintext or hash
                log = AuditLog.objects.filter(actor=user, action="password_change").latest("pk")
                self.assertEqual(log.ip, "127.0.0.1")
                self.assertEqual(log.before_state, "")
                self.assertEqual(log.after_state, "")
                self.assertNotIn("OldPass123", log.before_state + log.after_state)
                self.assertNotIn(new_secret, log.before_state + log.after_state)
                self.assertNotIn("pbkdf2_sha256$", log.before_state + log.after_state)

                # Logout: old password fails, new password succeeds
                client.post(reverse("logout"))
                bad_login = client.post(
                    reverse("login"),
                    {"username": user.username, "password": "OldPass123"},
                )
                self.assertContains(bad_login, GENERIC_FAILURE)
                good_login = client.post(
                    reverse("login"),
                    {"username": user.username, "password": new_secret},
                )
                self.assertRedirects(good_login, reverse("home"))

    def test_wrong_old_password_returns_400_and_no_echo(self):
        user = self.users[Role.PLAYER]
        original_hash = user.password
        self.client.force_login(user)
        response = self.client.post(
            self.url,
            {
                "old_password": "WrongOld99",
                "new_password": "ValidNew99",
                "confirm_password": "ValidNew99",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "当前口令不正确", status_code=400)
        self.assertNotContains(response, "WrongOld99", status_code=400)
        self.assertNotContains(response, "ValidNew99", status_code=400)
        user.refresh_from_db()
        self.assertEqual(user.password, original_hash)
        self.assertFalse(AuditLog.objects.filter(actor=user, action="password_change").exists())

    def test_weak_mismatched_and_reused_passwords_return_400_without_echo(self):
        user = self.users[Role.REFEREE]
        original_hash = user.password
        self.client.force_login(user)
        cases = [
            ("short1", "short1"),
            ("12345678", "12345678"),
            ("abcdefgh", "abcdefgh"),
            ("ValidNew1", "ValidNew2"),
            ("OldPass123", "OldPass123"),
        ]
        for new_pw, confirm_pw in cases:
            with self.subTest(new_pw=new_pw, confirm_pw=confirm_pw):
                response = self.client.post(
                    self.url,
                    {
                        "old_password": "OldPass123",
                        "new_password": new_pw,
                        "confirm_password": confirm_pw,
                    },
                )
                self.assertEqual(response.status_code, 400)
                self.assertNotContains(response, "OldPass123", status_code=400)
                self.assertNotContains(response, new_pw, status_code=400)
                self.assertNotContains(response, confirm_pw, status_code=400)
        user.refresh_from_db()
        self.assertEqual(user.password, original_hash)
        self.assertFalse(AuditLog.objects.filter(actor=user, action="password_change").exists())

    def test_missing_csrf_token_is_rejected(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.users[Role.STAFF])
        response = csrf_client.post(
            self.url,
            {
                "old_password": "OldPass123",
                "new_password": "NewPass456",
                "confirm_password": "NewPass456",
            },
        )
        self.assertEqual(response.status_code, 403)

    def test_password_change_page_has_csp_and_correct_nav_highlight(self):
        self.client.force_login(self.users[Role.PLAYER])
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Content-Security-Policy", response)
        self.assertIn("default-src 'self'", response["Content-Security-Policy"])
        self.assertNotContains(response, 'href="/matches/" aria-current="location"')
        self.assertContains(response, f'href="{self.url}" aria-current="page"')

    def test_change_invalidates_other_session_and_preserves_current(self):
        user = self.users[Role.PLAYER]
        other = Client()
        other.force_login(user)
        self.client.force_login(user)
        self.assertContains(self.client.get(reverse("home")), self.url)
        response = self.client.post(self.url, {
            "old_password": "OldPass123", "new_password": "FreshPass22",
            "confirm_password": "FreshPass22",
        })
        self.assertRedirects(response, reverse("home"))
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertRedirects(other.get(self.url), f"{reverse('login')}?next={self.url}")
        self.assertFalse(other.login(username=user.username, password="OldPass123"))
        self.assertTrue(other.login(username=user.username, password="FreshPass22"))

    def test_stale_password_change_cannot_overwrite_new_password(self):
        user = self.users[Role.REFEREE]
        stale = User.objects.get(pk=user.pk)
        change_password(user, "OldPass123", "FirstChange9")
        with self.assertRaises(PasswordChangeError):
            change_password(stale, "OldPass123", "SecondChange8")
        user.refresh_from_db()
        self.assertTrue(user.check_password("FirstChange9"))
        self.assertEqual(AuditLog.objects.filter(actor=user, action="password_change").count(), 1)
