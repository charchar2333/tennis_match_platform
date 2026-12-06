"""分配角色的请求入口。主责：曾子恒。"""
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.views.decorators.http import require_POST

from audit.services import client_ip
from org.models import User
from org.services import RoleAssignmentError, assign_role


@login_required
@require_POST
def assign_role_view(request, pk):
    target = User.objects.filter(pk=pk).first()
    if target is None:
        raise Http404
    try:
        assign_role(
            request.user,
            target,
            request.POST.get("new_role", ""),
            request.POST,
            client_ip(request),
        )
    except PermissionDenied as exc:
        return JsonResponse({"error": str(exc)}, status=403)
    except RoleAssignmentError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"id": target.id, "role": target.role})
