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
    original_start = models.DateTimeField("请假对应的开赛时间", null=True, editable=False)
    reason = models.TextField()

    def save(self, *args, **kwargs):
        if self._state.adding and self.original_start is None:
            self.original_start = self.fixture.scheduled_at
        super().save(*args, **kwargs)
    status = models.CharField(
        max_length=16,
        choices=LeaveStatus.choices,
        default=LeaveStatus.PENDING,
    )
    reject_reason = models.TextField(blank=True)

    class Meta:
        verbose_name = "请假单"


def active_leave_query():
    """只标记原时段仍在场上的申请人，保留历史审批记录。"""
    from django.db.models import OuterRef, Q

    return LeaveRequest.objects.filter(
        Q(applicant_id=OuterRef("player_a_id")) | Q(applicant_id=OuterRef("player_b_id"))
        | Q(applicant_id=OuterRef("referee_id")),
        fixture_id=OuterRef("pk"), original_start=OuterRef("scheduled_at"),
        status=LeaveStatus.APPROVED,
    )


class LeaveNotification(models.Model):
    class Event(models.TextChoices):
        SUBMITTED = "submitted", "新的请假申请"
        DECIDED = "decided", "请假审批结果"

    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    leave_request = models.ForeignKey(LeaveRequest, on_delete=models.CASCADE)
    event = models.CharField(max_length=16, choices=Event.choices)
    created_at = models.DateTimeField(auto_now_add=True)
