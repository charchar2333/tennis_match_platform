"""登录失败计数与锁定截止时间。主责：李哲。对应 SEC-REQ-01。"""
from django.conf import settings
from django.db import models


class LoginLock(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="login_lock",
    )
    failed_count = models.PositiveIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "登录锁定"


class CampusRegistration(models.Model):
    """未验证时保存短期凭据，注册完成后只保留邮箱与账号的绑定。"""
    email = models.EmailField(primary_key=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE,
        related_name="campus_registration",
    )
    sent_at = models.DateTimeField(null=True, db_index=True)
    digest = models.CharField(max_length=64, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
