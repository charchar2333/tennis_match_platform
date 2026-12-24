"""工作组、人员档案与角色维护。对应 UC-03、UC-04。"""
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F
from django.db.models.deletion import ProtectedError

from audit.services import record
from leave.models import LeaveNotification
from leave.services import LeaveError, notify_pending_leave_transfer
from org.models import Role, User, WorkGroup
from org.permissions import require_manager


class RoleAssignmentError(Exception):
    pass


class OrganizationError(Exception):
    def __init__(self, message, *, field=None):
        super().__init__(message)
        self.field = field


def _lock_management_write(actor):
    require_manager(actor)
    # Reserve the SQLite write transaction before checking groups, members and pending leave.
    if not User.objects.filter(pk=actor.pk, is_active=True, role=Role.MANAGER).update(role=F("role")):
        raise PermissionDenied("管理权限已变化，请重新登录。")


@transaction.atomic
def save_group(actor, name, ip, *, group_id=None):
    _lock_management_write(actor)
    names = WorkGroup.objects.filter(name__iexact=name).exclude(pk=group_id)
    if names.exists():
        raise OrganizationError("工作组名称已存在。", field="name")
    if group_id is None:
        group = WorkGroup.objects.create(name=name)
        record(actor=actor, action="org_group_create", ip=ip, after=f"group={group.pk} name={name}")
        return group

    group = WorkGroup.objects.select_for_update().filter(pk=group_id).first()
    if group is None:
        raise OrganizationError("工作组已不存在。")
    original_name = group.name
    if original_name != name:
        group.name = name
        group.save(update_fields=["name"])
        record(actor=actor, action="org_group_rename", ip=ip,
               before=f"group={group.pk} name={original_name}", after=f"group={group.pk} name={name}")
    return group


@transaction.atomic
def delete_group(actor, group_id, ip):
    _lock_management_write(actor)
    group = WorkGroup.objects.select_for_update().filter(pk=group_id).first()
    if group is None:
        raise OrganizationError("工作组已不存在。")
    try:
        group.delete()
    except ProtectedError as exc:
        raise OrganizationError("工作组仍有成员，无法删除。") from exc
    record(actor=actor, action="org_group_delete", ip=ip, before=f"group={group_id} name={group.name}")


def _check_member_details(username, group, *, member_id=None):
    if User.objects.filter(username__iexact=username).exclude(pk=member_id).exists():
        raise OrganizationError("账号已存在。", field="username")
    if not WorkGroup.objects.filter(pk=group.pk).exists():
        raise OrganizationError("所选工作组已不存在。", field="work_group")


@transaction.atomic
def create_member(actor, data, ip):
    _lock_management_write(actor)
    username = data["username"]
    group = data["work_group"]
    _check_member_details(username, group)
    member = User(username=username, first_name=data["first_name"], role=data["role"], work_group=group)
    try:
        validate_password(data["password"], user=member)
    except ValidationError as exc:
        raise OrganizationError("；".join(exc.messages), field="password") from exc
    member.set_password(data["password"])
    member.save(force_insert=True)
    record(actor=actor, action="org_member_create", ip=ip,
           after=f"user={member.pk} group={group.pk} role={member.role}")
    return member


@transaction.atomic
def update_member(actor, member_id, data, ip):
    _lock_management_write(actor)
    member = User.objects.select_for_update().filter(pk=member_id).first()
    if member is None:
        raise OrganizationError("人员档案已不存在。")
    old_group = member.work_group_id
    if data["original_group"] != (old_group or 0):
        raise OrganizationError("人员归属已变化，请返回人员列表重新核对。")
    if member.pk == actor.pk and not data["is_active"]:
        raise OrganizationError("管理人员不能停用自己的账号。", field="is_active")

    group = data["work_group"]
    _check_member_details(data["username"], group, member_id=member_id)
    before = f"user={member_id} group={old_group} active={member.is_active}"
    changes = {
        "username": data["username"], "first_name": data["first_name"],
        "work_group_id": group.pk, "is_active": data["is_active"],
    }
    if all(getattr(member, field) == value for field, value in changes.items()):
        return member
    for field, value in changes.items():
        setattr(member, field, value)
    member.save(update_fields=list(changes))
    transferred = old_group != group.pk
    if transferred:
        try:
            notice_count = notify_pending_leave_transfer(member)
        except LeaveError as exc:
            raise OrganizationError(str(exc), field="work_group") from exc
        record(actor=actor, action="org_member_transfer", ip=ip, before=before,
               after=f"user={member_id} group={group.pk} active={member.is_active} notices={notice_count}")
    else:
        record(actor=actor, action="org_member_update", ip=ip, before=before,
               after=f"user={member_id} group={group.pk} active={member.is_active}")
    return member


@transaction.atomic
def delete_member(actor, member_id, ip):
    _lock_management_write(actor)
    if actor.pk == member_id:
        raise OrganizationError("管理人员不能删除自己的账号。")
    member = User.objects.select_for_update().filter(pk=member_id).first()
    if member is None:
        raise OrganizationError("人员档案已不存在。")
    if member.assistant_logs.exists() or LeaveNotification.objects.filter(recipient_id=member_id).exists():
        raise OrganizationError("该人员已有业务记录，可停用账号并保留记录。")
    try:
        member.delete()
    except ProtectedError as exc:
        raise OrganizationError("该人员已有业务记录，可停用账号并保留记录。") from exc
    record(actor=actor, action="org_member_delete", ip=ip, before=f"user={member_id} group={member.work_group_id}")


def assign_role(actor, target, new_role, payload, ip):
    require_manager(actor)
    if new_role not in Role.values:
        raise RoleAssignmentError("角色不在四档之内")
    if actor.pk == target.pk and new_role != Role.MANAGER:
        raise RoleAssignmentError("管理人员不能降低自己的管理权限")
    before = target.role
    with transaction.atomic():
        require_manager(User.objects.select_for_update().filter(pk=actor.pk, is_active=True).first())
        updated = User.objects.filter(pk=target.pk, role=before).update(role=new_role)
        if not updated:
            raise RoleAssignmentError("目标角色已变化，请重新核对后再试")
        record(
            actor=actor,
            action="role_change",
            ip=ip,
            before=f"user={target.pk} role={before}",
            after=f"user={target.pk} role={new_role}",
        )
    target.role = new_role
    return target
