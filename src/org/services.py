"""工作组维护、人员档案管理与角色分配。主责：曾子恒。对应 UC-03、UC-04、SEC-REQ-04 ~ SEC-REQ-07。"""
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError

from audit.services import record
from org.models import Role, User, WorkGroup
from org.permissions import require_manager

WORKGROUP_NAME_LIMIT = 40
USERNAME_LIMIT = 150


class OrgError(Exception):
    pass


class RoleAssignmentError(OrgError):
    pass


def reject_multiple_work_groups(payload):
    if payload is None or not hasattr(payload, "getlist"):
        return
    if len(payload.getlist("work_group")) > 1:
        raise OrgError("每名人员只能归属一个工作组")


def _clean_group_name(name, *, exclude_pk=None):
    clean = (name or "").strip()
    if not clean or len(clean) > WORKGROUP_NAME_LIMIT:
        raise OrgError(f"工作组名称须为 1–{WORKGROUP_NAME_LIMIT} 字")
    queryset = WorkGroup.objects.filter(name=clean)
    if exclude_pk is not None:
        queryset = queryset.exclude(pk=exclude_pk)
    if queryset.exists():
        raise OrgError("该工作组名称已存在")
    return clean


def _clean_username(username, *, exclude_pk=None):
    clean = (username or "").strip()
    if not clean or len(clean) > USERNAME_LIMIT:
        raise OrgError(f"用户名须为 1–{USERNAME_LIMIT} 个字符")
    try:
        User.username_validator(clean)
    except ValidationError as exc:
        raise OrgError("用户名格式不正确，仅支持字母、数字及 @/./+/-/_ 字符") from exc
    queryset = User.objects.filter(username=clean)
    if exclude_pk is not None:
        queryset = queryset.exclude(pk=exclude_pk)
    if queryset.exists():
        raise OrgError("该用户名已存在")
    return clean


def _resolve_work_group(work_group):
    if work_group is None or work_group == "":
        raise OrgError("请为人员指定一个有效工作组")
    if isinstance(work_group, WorkGroup):
        if work_group.pk is None or not WorkGroup.objects.filter(pk=work_group.pk).exists():
            raise OrgError("请为人员指定一个有效工作组")
        return work_group
    try:
        group_id = int(work_group)
    except (TypeError, ValueError) as exc:
        raise OrgError("请为人员指定一个有效工作组") from exc
    group = WorkGroup.objects.filter(pk=group_id).first()
    if group is None:
        raise OrgError("请为人员指定一个有效工作组")
    return group


def assign_role(actor, target, new_role, payload, ip):
    require_manager(actor)
    if new_role not in Role.values:
        raise RoleAssignmentError("角色不在四档之内")
    if actor.pk == target.pk and new_role != Role.MANAGER:
        raise RoleAssignmentError("不能降级当前登录的管理人员账号")
    with transaction.atomic():
        locked = User.objects.select_for_update().get(pk=target.pk)
        before = locked.role
        locked.role = new_role
        locked.save(update_fields=["role"])
        record(
            actor=actor,
            action="role_change",
            ip=ip,
            before=before,
            after=new_role,
        )
    target.role = new_role
    return target


def create_work_group(actor, name, *, ip=None):
    require_manager(actor)
    clean_name = _clean_group_name(name)
    with transaction.atomic():
        try:
            group = WorkGroup.objects.create(name=clean_name)
        except IntegrityError as exc:
            raise OrgError("该工作组名称已存在") from exc
        record(
            actor=actor,
            action="workgroup_create",
            ip=ip,
            before="",
            after=f"group={group.pk}:{group.name}",
        )
    return group


def update_work_group(actor, group, name, *, ip=None):
    require_manager(actor)
    clean_name = _clean_group_name(name, exclude_pk=group.pk)
    with transaction.atomic():
        locked = WorkGroup.objects.select_for_update().get(pk=group.pk)
        old_name = locked.name
        locked.name = clean_name
        try:
            locked.save(update_fields=["name"])
        except IntegrityError as exc:
            raise OrgError("该工作组名称已存在") from exc
        record(
            actor=actor,
            action="workgroup_update",
            ip=ip,
            before=old_name,
            after=locked.name,
        )
    return locked


def delete_work_group(actor, group, *, ip=None):
    require_manager(actor)
    with transaction.atomic():
        locked = WorkGroup.objects.select_for_update().get(pk=group.pk)
        if locked.members.exists():
            raise OrgError("该工作组仍有所属人员，无法删除")
        pk, old_name = locked.pk, locked.name
        try:
            locked.delete()
        except ProtectedError as exc:
            raise OrgError("该工作组仍有所属人员，无法删除") from exc
        record(
            actor=actor,
            action="workgroup_delete",
            ip=ip,
            before=f"group={pk}:{old_name}",
            after="",
        )


def create_member(actor, username, work_group, role, password, *, payload=None, ip=None):
    require_manager(actor)
    reject_multiple_work_groups(payload)
    clean_username = _clean_username(username)
    group = _resolve_work_group(work_group)
    if role not in Role.values:
        raise OrgError("角色不在四档之内")
    raw_password = password or ""
    try:
        validate_password(raw_password, user=User(username=clean_username))
    except ValidationError as exc:
        raise OrgError("；".join(exc.messages)) from exc
    with transaction.atomic():
        try:
            member = User.objects.create_user(
                username=clean_username,
                password=raw_password,
                role=role,
                work_group=group,
            )
        except IntegrityError as exc:
            raise OrgError("该用户名已存在") from exc
        record(
            actor=actor,
            action="member_create",
            ip=ip,
            before="",
            after=f"user={member.username} role={member.role} group={group.name}",
        )
    return member


def update_member(actor, target, username, work_group, role, *, payload=None, ip=None):
    require_manager(actor)
    reject_multiple_work_groups(payload)
    clean_username = _clean_username(username, exclude_pk=target.pk)
    group = _resolve_work_group(work_group)
    if role not in Role.values:
        raise OrgError("角色不在四档之内")
    if actor.pk == target.pk and role != Role.MANAGER:
        raise OrgError("不能降级当前登录的管理人员账号")
    with transaction.atomic():
        locked = User.objects.select_for_update().select_related("work_group").get(pk=target.pk)
        old_username = locked.username
        old_role = locked.role
        old_group_name = locked.work_group.name if locked.work_group else ""
        locked.username = clean_username
        locked.work_group = group
        locked.role = role
        try:
            locked.save(update_fields=["username", "work_group", "role"])
        except IntegrityError as exc:
            raise OrgError("该用户名已存在") from exc
        record(
            actor=actor,
            action="member_update",
            ip=ip,
            before=f"user={old_username} role={old_role} group={old_group_name}",
            after=f"user={locked.username} role={locked.role} group={group.name}",
        )
        if old_role != role:
            record(
                actor=actor,
                action="role_change",
                ip=ip,
                before=old_role,
                after=role,
            )
    return locked


def delete_member(actor, target, *, ip=None):
    require_manager(actor)
    if actor.pk == target.pk:
        raise OrgError("不能删除当前登录的管理人员账号")
    with transaction.atomic():
        locked = User.objects.select_for_update().select_related("work_group").get(pk=target.pk)
        old_username = locked.username
        old_role = locked.role
        old_group_name = locked.work_group.name if locked.work_group else ""
        try:
            locked.delete()
        except ProtectedError as exc:
            raise OrgError(
                "该人员已有审计或业务关联记录，为保障审计不可抵赖与业务完整性，禁止删除"
            ) from exc
        record(
            actor=actor,
            action="member_delete",
            ip=ip,
            before=f"user={old_username} role={old_role} group={old_group_name}",
            after="",
        )
