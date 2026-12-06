"""请假单。状态只有待审批、已批准、已驳回。主责：卢杨鹏。"""
from django.conf import settings
from django.db import models


class LeaveStatus(models.TextChoices):
    PENDING = "pending", "待审批"
    APPROVED = "approved", "已批准"
    REJECTED = "rejected", "已驳回"


class LeaveRequest(models.Model):
    applicant = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="leave_requests",
    )
    fixture = models.ForeignKey(
        "matches.Fixture",
        on_delete=models.PROTECT,
        related_name="leave_requests",
    )
    reason = models.TextField()
    status = models.CharField(
        max_length=16,
        choices=LeaveStatus.choices,
        default=LeaveStatus.PENDING,
    )
    reject_reason = models.TextField(blank=True)

    class Meta:
        verbose_name = "请假单"
