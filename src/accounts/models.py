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
