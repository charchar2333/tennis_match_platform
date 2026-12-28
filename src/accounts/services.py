"""登录失败锁定、统一失败提示与口令修改。主责：李哲。对应 UC-02、SEC-REQ-01、SEC-REQ-05、SEC-REQ-10。"""
from datetime import timedelta

from django.contrib.auth import login as start_session
from django.contrib.auth.forms import UsernameField
from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import LoginLock
from audit.services import client_ip, record
from org.models import User

GENERIC_FAILURE = "账号或口令不正确"
LOCKED_MESSAGE = "账号已锁定，请稍后再试"
FAILURE_LIMIT = 5
LOCK_MINUTES = 10


class PasswordChangeError(Exception):
    pass


class LoginResult:
    def __init__(self, ok, message):
        self.ok = ok
        self.message = message


def login_with_policy(request, username, password):
    ip = client_ip(request)
    now = timezone.now()
    # 与 UserCreationForm 使用相同的 Unicode 规范化和长度限制。
    try:
        username = UsernameField(max_length=User._meta.get_field("username").max_length).clean(username)
    except ValidationError:
        record(action="login_failure", ip=ip, after="invalid_username")
        return LoginResult(False, GENERIC_FAILURE)
    # 新选手的昵称仅供展示。保留旧账号的用户名登录，避免影响存量角色。
    user = User.objects.filter(username=username, campus_registration__isnull=True).first()
    if user is None and "@" in username:
        user = User.objects.filter(campus_registration__email=username.lower()).first()
    if user is not None and _is_locked(user, now):
        record(actor=user, action="login_failure", ip=ip, after="locked")
        return LoginResult(False, LOCKED_MESSAGE)
    raw_password = password or ""
    if user is None or not user.is_active or not user.has_usable_password():
        # Match the normal password-verification work factor without storing a hash.
        make_password(raw_password)
        password_ok = False
    else:
        password_ok = user.check_password(raw_password)
    if not password_ok:
        if user is not None:
            _register_failure(user, now)
        record(
            actor=user,
            action="login_failure",
            ip=ip,
            after="invalid_credentials",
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


def change_password(user, old_password, new_password, *, confirm_password=None, ip=None):
    if user is None or not getattr(user, "is_authenticated", False):
        raise PasswordChangeError("请先登录")
    old_value = old_password or ""
    new_value = new_password or ""
    if not user.check_password(old_value):
        raise PasswordChangeError("当前口令不正确")
    if confirm_password is not None and new_value != confirm_password:
        raise PasswordChangeError("两次输入的新口令不一致")
    if old_value == new_value:
        raise PasswordChangeError("新口令不能与当前口令相同")
    try:
        validate_password(new_value, user=user)
    except ValidationError as exc:
        raise PasswordChangeError("；".join(exc.messages)) from exc
    encoded = make_password(new_value)
    with transaction.atomic():
        updated = User.objects.filter(pk=user.pk, is_active=True, password=user.password).update(password=encoded)
        if not updated:
            raise PasswordChangeError("账号信息已变化，请重新登录后再试")
        record(actor=user, action="password_change", ip=ip)
    user.password = encoded
    return user
