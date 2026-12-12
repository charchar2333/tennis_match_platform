"""角色分配。主责：曾子恒。对应 UC-04、SEC-REQ-06、SEC-REQ-07。"""
from audit.services import record
from org.models import Role
from org.permissions import require_manager


class RoleAssignmentError(Exception):
    pass


def assign_role(actor, target, new_role, payload, ip):
    require_manager(actor)
    if new_role not in Role.values:
        raise RoleAssignmentError("角色不在四档之内")
    before = target.role
    target.role = new_role
    target.save(update_fields=["role"])
    record(
        actor=actor,
        action="role_change",
        ip=ip,
        before=before,
        after=new_role,
    )
    return target
