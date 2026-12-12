"""登录失败锁定与统一失败提示。主责：李哲。对应 SEC-REQ-01、SEC-REQ-10。"""
from datetime import timedelta

from django.contrib.auth import login as start_session
from django.db import transaction
from django.utils import timezone

from accounts.models import LoginLock
from audit.services import client_ip, record
from org.models import User

GENERIC_FAILURE = "用户名或口令不正确"
LOCKED_MESSAGE = "账号已锁定，请稍后再试"
FAILURE_LIMIT = 5
LOCK_MINUTES = 10


class LoginResult:
    def __init__(self, ok, message):
        self.ok = ok
        self.message = message


def login_with_policy(request, username, password):
    username = (username or "").strip()
    ip = client_ip(request)
    now = timezone.now()
    user = User.objects.filter(username=username).first()
    if user is not None and _is_locked(user, now):
        record(actor=user, action="login_failure", ip=ip, after="locked")
        return LoginResult(False, LOCKED_MESSAGE)
    password_ok = (
        user is not None and user.is_active and user.check_password(password or "")
    )
    if not password_ok:
        if user is not None:
            _register_failure(user, now)
        record(
            actor=user,
            action="login_failure",
            ip=ip,
            after="" if user is not None else username,
        )
        return LoginResult(False, GENERIC_FAILURE)
    _clear_failures(user)
    start_session(request, user)
    record(actor=user, action="login_success", ip=ip)
    return LoginResult(True, "")


def _is_locked(user, now):
    lock = LoginLock.objects.filter(user=user).first()
    return bool(lock and lock.locked_until and lock.locked_until > now)


def _register_failure(user, now):
    with transaction.atomic():
        LoginLock.objects.get_or_create(user=user)
        lock = LoginLock.objects.select_for_update().get(user=user)
        if lock.locked_until and lock.locked_until > now:
            return
        if lock.locked_until and lock.locked_until <= now:
            lock.failed_count = 0
            lock.locked_until = None
        lock.failed_count += 1
        if lock.failed_count >= FAILURE_LIMIT:
            lock.locked_until = now + timedelta(minutes=LOCK_MINUTES)
        lock.save()


def _clear_failures(user):
    LoginLock.objects.filter(user=user).update(failed_count=0, locked_until=None)
