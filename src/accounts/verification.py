"""校园邮箱注册。验证码与邮箱绑定，审核记录不包含邮箱或验证码。"""
import secrets
from datetime import timedelta
from smtplib import SMTPException

from django.conf import settings
from django.core.mail import send_mail
from django.db.models import F, Q
from django.utils import timezone
from django.utils.crypto import salted_hmac

from accounts.models import CampusRegistration
from audit.models import AuditLog
from audit.services import record
from org.models import User

LIFETIME = timedelta(minutes=5)
COOLDOWN = timedelta(seconds=60)
MAX_ATTEMPTS = 5
UNAVAILABLE = "暂时无法发送邮件，请稍后重试或联系管理员。"
SENT = "若该邮箱可用于注册，验证码将发送至该邮箱，5 分钟内有效。"


def _digest(email, code):
    return salted_hmac("accounts.registration", f"{email}:{code}", algorithm="sha256").hexdigest()


def send_registration_code(email, ip):
    now = timezone.now()
    if settings.EMAIL_BACKEND.endswith("smtp.EmailBackend") and not (
        settings.EMAIL_HOST and settings.DEFAULT_FROM_EMAIL
    ):
        return UNAVAILABLE, 503
    if AuditLog.objects.filter(
        ip=ip, action__in=["registration_code_sent", "registration_code_failed"],
        at__gt=now - timedelta(minutes=10),
    ).count() >= 10:
        return "发送请求过多，请稍后再试。", 429
    if User.objects.filter(Q(email__iexact=email) | Q(username__iexact=email)).exists():
        return SENT, 200

    CampusRegistration.objects.filter(user=None, sent_at__lte=now - LIFETIME).delete()
    CampusRegistration.objects.get_or_create(email=email)
    code = f"{secrets.randbelow(1000000):06d}"
    digest = _digest(email, code)
    pending = CampusRegistration.objects.filter(pk=email, user=None)
    # 条件写入确保并发点击时只有一次发送取得资格。
    if not pending.filter(Q(sent_at=None) | Q(sent_at__lte=now - COOLDOWN)).update(
        sent_at=now, attempts=0, digest=digest,
    ):
        return "请在上次发送 60 秒后重试。", 429
    try:
        count = send_mail(
            "校内网球赛事管理平台注册验证码",
            f"你的注册验证码为 {code}，5 分钟内有效。请勿转发。如非本人操作，请忽略本邮件。",
            settings.DEFAULT_FROM_EMAIL or "tennis@localhost", [email],
        )
    except (SMTPException, OSError):
        count = 0
    if not count:
        pending.filter(sent_at=now).delete()
        record(action="registration_code_failed", ip=ip)
        return UNAVAILABLE, 503
    record(action="registration_code_sent", ip=ip)
    return SENT, 200


def verify_registration_code(email, code):
    """在注册事务内调用，先以条件更新占用一次尝试，再校验。"""
    pending = CampusRegistration.objects.filter(
        pk=email, user=None, sent_at__gt=timezone.now() - LIFETIME,
    )
    if not pending.filter(attempts__lt=MAX_ATTEMPTS).update(attempts=F("attempts") + 1):
        return False
    return secrets.compare_digest(pending.get().digest, _digest(email, code))

