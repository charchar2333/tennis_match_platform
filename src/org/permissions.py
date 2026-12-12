"""服务端角色校验。只读取会话用户的角色。主责：曾子恒。对应 SEC-REQ-06。"""
from django.core.exceptions import PermissionDenied

from org.models import Role


def require_role(user, *roles):
    if user is None or not getattr(user, "is_authenticated", False):
        raise PermissionDenied("未登录")
    if user.role not in roles:
        raise PermissionDenied("无权执行该操作")


def require_manager(user):
    require_role(user, Role.MANAGER)
