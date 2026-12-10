"""请假申请与审批。获批不修改场次。主责：卢杨鹏。对应 SEC-REQ-02、SEC-REQ-08。"""
from audit.services import record
from leave.models import LeaveRequest, LeaveStatus
from org.models import Role
from org.permissions import require_manager

REASON_LIMIT = 500


class DirectStatusError(Exception):
    def __init__(self):
        super().__init__("请求不得携带目标状态")


class LeaveError(Exception):
    pass


def visible_leave(user, pk):
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    found = LeaveRequest.objects.filter(pk=pk)
    if user.role == Role.MANAGER:
        if user.work_group_id is None:
            return None
        return found.filter(applicant__work_group_id=user.work_group_id).first()
    return found.filter(applicant=user).first()


def submit_leave(applicant, fixture, reason, payload, ip):
    if "status" in payload:
        raise DirectStatusError()
    text = (reason or "").strip()
    if not text or len(text) > REASON_LIMIT:
        raise LeaveError("事由未通过校验")
    if fixture is None or not fixture.schedule_published:
        raise LeaveError("场次未发布")
    if applicant.role == Role.PLAYER and applicant.id not in {
        fixture.player_a_id,
        fixture.player_b_id,
    }:
        raise LeaveError("只能为自己的参赛场次请假")
    if applicant.role == Role.REFEREE and applicant.id != fixture.referee_id:
        raise LeaveError("只能为自己的执裁场次请假")
    if applicant.role not in {Role.PLAYER, Role.REFEREE}:
        raise LeaveError("只有选手或裁判可以申请请假")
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
    return leave


def decide_leave(manager, leave, action, reject_reason, payload, ip):
    if "status" in payload:
        raise DirectStatusError()
    require_manager(manager)
    if manager.work_group_id is None or manager.work_group_id != leave.applicant.work_group_id:
        raise LeaveError("只能审批本组请假")
    if leave.status != LeaveStatus.PENDING:
        raise LeaveError("已结束的请假单不能再次审批")
    before = leave.status
    if action == "approve":
        leave.status = LeaveStatus.APPROVED
    elif action == "reject":
        text = (reject_reason or "").strip()
        if not text:
            raise LeaveError("驳回必须填写原因")
        leave.reject_reason = text
        leave.status = LeaveStatus.REJECTED
    else:
        raise DirectStatusError()
    leave.save(update_fields=["status", "reject_reason"])
    record(
        actor=manager,
        action="leave_decide",
        ip=ip,
        before=before,
        after=leave.status,
    )
    return leave
