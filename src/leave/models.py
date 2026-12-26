"""请假单。状态只有待审批、已批准、已驳回。主责：卢杨鹏。"""
from django.conf import settings
from django.db import models
from django.db.models import OuterRef, Q


class LeaveStatus(models.TextChoices):
    PENDING = "pending", "待审批"
    APPROVED = "approved", "已批准"
    REJECTED = "rejected", "已驳回"


class LeaveRole(models.TextChoices):
    UNKNOWN = "", "待核实"
    PLAYER = "player", "选手"
    REFEREE = "referee", "主裁"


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
    original_start = models.DateTimeField("请假原时段", null=True, editable=False)
    original_role = models.CharField(
        "请假时场上身份", max_length=16, choices=LeaveRole.choices,
        blank=True, default=LeaveRole.UNKNOWN, editable=False,
    )
    snapshot_inferred = models.BooleanField("历史信息待核实", default=False, editable=False)
    reason = models.TextField()
    status = models.CharField(
        max_length=16,
        choices=LeaveStatus.choices,
        default=LeaveStatus.PENDING,
    )
    reject_reason = models.TextField(blank=True)

    class Meta:
        verbose_name = "请假单"

    def save(self, *args, **kwargs):
        # 保持 ORM 创建及演示数据入口的原时段快照与服务入口一致。
        if self._state.adding:
            if self.original_start is None:
                self.original_start = self.fixture.scheduled_at
            if not self.original_role:
                if self.applicant_id in (self.fixture.player_a_id, self.fixture.player_b_id):
                    self.original_role = LeaveRole.PLAYER
                elif self.applicant_id == self.fixture.referee_id:
                    self.original_role = LeaveRole.REFEREE
        super().save(*args, **kwargs)


def active_leave_query():
    """供赛事和助手按原场次及原时段查询仍缺席的人员，不读取私人事由。"""
    return LeaveRequest.objects.filter(
        Q(applicant_id=OuterRef("player_a_id")) | Q(applicant_id=OuterRef("player_b_id"))
        | Q(applicant_id=OuterRef("referee_id")),
        fixture_id=OuterRef("pk"), original_start=OuterRef("scheduled_at"),
        status=LeaveStatus.APPROVED, fixture__result_published=False,
    )


class LeaveNotification(models.Model):
    class Event(models.TextChoices):
        SUBMITTED = "submitted", "新的请假申请"
        DECIDED = "decided", "请假审批结果"
        TRANSFERRED = "transferred", "转组待审批请假"

    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    leave_request = models.ForeignKey(LeaveRequest, on_delete=models.CASCADE)
    event = models.CharField(max_length=16, choices=Event.choices)
    created_at = models.DateTimeField(auto_now_add=True)
