"""请假申请与审批。获批不修改场次。主责：卢杨鹏。对应 SEC-REQ-02、SEC-REQ-08。"""
from django.db import transaction
from django.db.models import Exists, F

from audit.services import record
from leave.models import LeaveNotification, LeaveRequest, LeaveStatus
from matches.models import Fixture
from org.models import Role, User
from org.permissions import require_manager

REASON_LIMIT = 500
WORK_GROUP_REQUIRED = "请联系管理员分配工作组后再申请"
BLOCKING_STATUSES = (LeaveStatus.PENDING, LeaveStatus.APPROVED)


class LeaveError(Exception):
    pass


class DirectStatusError(LeaveError):
    def __init__(self):
        super().__init__("请求不得携带目标状态")


def visible_leaves(user):
    requests = LeaveRequest.objects.all()
    if user is None or not user.is_authenticated:
        return requests.none()
    if user.role == Role.MANAGER:
        if user.work_group_id is None:
            return requests.none()
        return requests.filter(applicant__work_group_id=user.work_group_id)
    return requests.filter(applicant=user)


def visible_leave(user, pk):
    return visible_leaves(user).select_related("applicant").filter(pk=pk).first()


def _notify_group_managers(group_id, leave_ids, event, *, exclude_recipient=None):
    managers = list(User.objects.filter(
        role=Role.MANAGER, work_group_id=group_id, is_active=True,
    ).exclude(pk=exclude_recipient).values_list("pk", flat=True))
    if not managers and event == LeaveNotification.Event.TRANSFERRED:
        raise LeaveError("请先为目标组安排启用的管理人员，再转组。")
    notifications = LeaveNotification.objects.bulk_create([
        LeaveNotification(recipient_id=manager_id, leave_request_id=leave_id, event=event)
        for leave_id in leave_ids for manager_id in managers
    ])
    return len(notifications)


def notify_pending_leave_transfer(applicant):
    """Hand off pending requests in the same transaction as the membership change."""
    pending_ids = list(LeaveRequest.objects.filter(
        applicant=applicant, status=LeaveStatus.PENDING,
    ).values_list("pk", flat=True))
    if not pending_ids:
        return 0
    return _notify_group_managers(
        applicant.work_group_id, pending_ids, LeaveNotification.Event.TRANSFERRED,
        exclude_recipient=applicant.pk,
    )


def _lock_fixture(fixture_id):
    # 先执行无值变化的 UPDATE，取得 SQLite 写锁（其他支持行锁的库锁定该场次）。
    # 申请与审批在同一事务内使用它，防止同时检查通过后各自写入。
    if not Fixture.objects.filter(pk=fixture_id).update(scheduled_at=F("scheduled_at")):
        raise LeaveError("场次已不存在，请刷新后重试")
    return Fixture.objects.get(pk=fixture_id)


@transaction.atomic
def submit_leave(applicant, fixture, reason, payload, ip, *, expected_revision=None):
    if "status" in payload:
        raise DirectStatusError()
    if applicant.role not in {Role.PLAYER, Role.REFEREE}:
        raise LeaveError("只有选手或裁判可以申请请假")
    if applicant.work_group_id is None:
        raise LeaveError(WORK_GROUP_REQUIRED)
    text = (reason or "").strip()
    if not text or len(text) > REASON_LIMIT:
        raise LeaveError("请填写 1–500 字的请假事由")
    if fixture is None:
        raise LeaveError("请选择已发布的场次")
    current = _lock_fixture(fixture.pk)
    if current.scheduled_at != fixture.scheduled_at:
        raise LeaveError("场次时间已更新，请刷新后重试")
    if current.revision != fixture.revision or (
        expected_revision is not None and current.revision != expected_revision
    ):
        raise LeaveError("场次已更新，请刷新并重新确认")
    fixture = current
    applicant = User.objects.filter(pk=applicant.pk, is_active=True).first()
    if applicant is None or applicant.role not in {Role.PLAYER, Role.REFEREE}:
        raise LeaveError("只有选手或裁判可以申请请假")
    if applicant.work_group_id is None:
        raise LeaveError(WORK_GROUP_REQUIRED)
    if not fixture.schedule_published or fixture.result_published:
        raise LeaveError("请选择已发布的场次")
    if applicant.role == Role.PLAYER and applicant.id not in {
        fixture.player_a_id,
        fixture.player_b_id,
    }:
        raise LeaveError("只能为自己的参赛场次请假")
    if applicant.role == Role.REFEREE and applicant.id != fixture.referee_id:
        raise LeaveError("只能为自己的执裁场次请假")
    if LeaveRequest.objects.filter(
        applicant=applicant, fixture=fixture, original_start=fixture.scheduled_at,
        status__in=BLOCKING_STATUSES,
    ).exists():
        raise LeaveError("本场次当前时段已有待审批或已批准的请假申请")
    leave = LeaveRequest.objects.create(
        applicant=applicant,
        fixture=fixture,
        original_start=fixture.scheduled_at,
        original_role=applicant.role,
        reason=text,
        status=LeaveStatus.PENDING,
    )
    record(
        actor=applicant,
        action="leave_submit",
        ip=ip,
        before="",
        after=f"leave={leave.pk} status={LeaveStatus.PENDING}",
    )
    _notify_group_managers(applicant.work_group_id, [leave.pk], LeaveNotification.Event.SUBMITTED)
    return leave


def decide_leave(manager, leave, action, reject_reason, payload, ip):
    if "status" in payload:
        raise DirectStatusError()
    require_manager(manager)
    if manager.pk == leave.applicant_id:
        raise LeaveError("本人申请须由其他同组管理人员审批。")
    if manager.work_group_id is None or manager.work_group_id != leave.applicant.work_group_id:
        raise LeaveError("只能审批本组请假")
    if leave.status != LeaveStatus.PENDING:
        raise LeaveError("已结束的请假单不能再次审批")
    if action == "approve":
        status = LeaveStatus.APPROVED
        reason = ""
    elif action == "reject":
        status = LeaveStatus.REJECTED
        reason = (reject_reason or "").strip()
        if not reason:
            raise LeaveError("驳回必须填写原因")
    else:
        raise LeaveError("请选择同意或驳回")

    same_group = User.objects.filter(work_group_id=manager.work_group_id).values("pk")
    active_manager = User.objects.filter(
        pk=manager.pk, role=Role.MANAGER, work_group_id=manager.work_group_id, is_active=True,
    )
    with transaction.atomic():
        _lock_fixture(leave.fixture_id)
        pending = LeaveRequest.objects.filter(
            Exists(active_manager), pk=leave.pk,
            status=LeaveStatus.PENDING, applicant_id__in=same_group,
        )
        if not pending.exists():
            raise LeaveError("请假单已处理或不在你的审批范围内")
        # 兼容旧版本遗留的重复待审批单：允许驳回，但不能再次批准。
        if status == LeaveStatus.APPROVED and LeaveRequest.objects.filter(
            applicant_id=leave.applicant_id, fixture_id=leave.fixture_id,
            original_start=leave.original_start, status=LeaveStatus.APPROVED,
        ).exclude(pk=leave.pk).exists():
            raise LeaveError("该申请人本场次原时段已有已批准的请假申请")
        # 状态和对象范围在同一条 UPDATE 中校验，避免使用过期的请假单覆盖决定。
        if not pending.update(status=status, reject_reason=reason):
            raise LeaveError("请假单已处理或不在你的审批范围内")
        record(
            actor=manager,
            action="leave_decide",
            ip=ip,
            before=f"leave={leave.pk} status={LeaveStatus.PENDING}",
            after=f"leave={leave.pk} status={status}",
        )
        LeaveNotification.objects.create(
            recipient_id=leave.applicant_id,
            leave_request=leave,
            event=LeaveNotification.Event.DECIDED,
        )
    leave.status = status
    leave.reject_reason = reason
    return leave
