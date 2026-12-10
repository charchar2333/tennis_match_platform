"""请假申请与审批。获批不修改场次。主责：卢杨鹏。对应 SEC-REQ-02、SEC-REQ-08。"""
from django.db import transaction
from django.db.models import Exists

from audit.services import record
from leave.models import LeaveNotification, LeaveRequest, LeaveStatus
from org.models import Role, User
from org.permissions import require_manager

REASON_LIMIT = 500
WORK_GROUP_REQUIRED = "请联系管理员分配工作组后再申请"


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


@transaction.atomic
def submit_leave(applicant, fixture, reason, payload, ip):
    if "status" in payload:
        raise DirectStatusError()
    if applicant.role not in {Role.PLAYER, Role.REFEREE}:
        raise LeaveError("只有选手或裁判可以申请请假")
    if applicant.work_group_id is None:
        raise LeaveError(WORK_GROUP_REQUIRED)
    text = (reason or "").strip()
    if not text or len(text) > REASON_LIMIT:
        raise LeaveError("请填写 1–500 字的请假事由")
    if fixture is None or not fixture.schedule_published:
        raise LeaveError("请选择已发布的场次")
    if applicant.role == Role.PLAYER and applicant.id not in {
        fixture.player_a_id,
        fixture.player_b_id,
    }:
        raise LeaveError("只能为自己的参赛场次请假")
    if applicant.role == Role.REFEREE and applicant.id != fixture.referee_id:
        raise LeaveError("只能为自己的执裁场次请假")
    leave = LeaveRequest.objects.create(
        applicant=applicant,
        fixture=fixture,
        reason=text,
        status=LeaveStatus.PENDING,
    )
    record(
        actor=applicant,
        action="leave_submit",
        ip=ip,
        before="",
        after=LeaveStatus.PENDING,
    )
    managers = User.objects.filter(
        role=Role.MANAGER, work_group_id=applicant.work_group_id, is_active=True,
    ).values_list("pk", flat=True)
    LeaveNotification.objects.bulk_create([
        LeaveNotification(
            recipient_id=manager_id, leave_request=leave, event=LeaveNotification.Event.SUBMITTED,
        )
        for manager_id in managers
    ])
    return leave


def decide_leave(manager, leave, action, reject_reason, payload, ip):
    if "status" in payload:
        raise DirectStatusError()
    require_manager(manager)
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
        # 状态和对象范围在同一条 UPDATE 中校验，避免使用过期的请假单覆盖决定。
        updated = LeaveRequest.objects.filter(
            Exists(active_manager),
            pk=leave.pk,
            status=LeaveStatus.PENDING,
            applicant_id__in=same_group,
        ).update(status=status, reject_reason=reason)
        if not updated:
            raise LeaveError("请假单已处理或不在你的审批范围内")
        record(
            actor=manager,
            action="leave_decide",
            ip=ip,
            before=LeaveStatus.PENDING,
            after=status,
        )
        LeaveNotification.objects.create(
            recipient_id=leave.applicant_id,
            leave_request=leave,
            event=LeaveNotification.Event.DECIDED,
        )
    leave.status = status
    leave.reject_reason = reason
    return leave
