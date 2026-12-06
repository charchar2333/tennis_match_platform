"""只追加的审计日志。主责：荣欣欣。对应 SEC-REQ-07。"""
from django.conf import settings
from django.db import models


class AuditLogQuerySet(models.QuerySet):
    def delete(self):
        raise PermissionError("审计日志不能删除")

    def update(self, **kwargs):
        raise PermissionError("审计日志不能修改")


class AuditLog(models.Model):
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="audit_logs",
    )
    action = models.CharField(max_length=40)
    ip = models.GenericIPAddressField(null=True, blank=True)
    at = models.DateTimeField(auto_now_add=True, db_index=True)
    before_state = models.TextField(blank=True)
    after_state = models.TextField(blank=True)

    objects = AuditLogQuerySet.as_manager()

    class Meta:
        verbose_name = "审计日志"

    def delete(self, using=None, keep_parents=False):
        raise PermissionError("审计日志不能删除")
