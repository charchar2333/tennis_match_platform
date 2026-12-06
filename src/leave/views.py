"""请假的请求入口。主责：卢杨鹏。"""
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.views.decorators.http import require_POST

from audit.services import client_ip
from leave.services import (
    DirectStatusError,
    LeaveError,
    decide_leave,
    submit_leave,
    visible_leave,
)
from matches.models import Fixture


@login_required
def detail(request, pk):
    leave = visible_leave(request.user, pk)
    if leave is None:
        raise Http404
    return JsonResponse(
        {"id": leave.id, "status": leave.status, "reason": leave.reason}
    )


@login_required
@require_POST
def submit_view(request):
    fixture = Fixture.objects.filter(pk=request.POST.get("fixture_id")).first()
    try:
        leave = submit_leave(
            request.user,
            fixture,
            request.POST.get("reason", ""),
            request.POST,
            client_ip(request),
        )
    except DirectStatusError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except LeaveError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"id": leave.id, "status": leave.status})


@login_required
@require_POST
def decide_view(request, pk):
    leave = visible_leave(request.user, pk)
    if leave is None:
        raise Http404
    try:
        decide_leave(
            request.user,
            leave,
            request.POST.get("action", ""),
            request.POST.get("reject_reason", ""),
            request.POST,
            client_ip(request),
        )
    except DirectStatusError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except PermissionDenied as exc:
        return JsonResponse({"error": str(exc)}, status=403)
    except LeaveError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"id": leave.id, "status": leave.status})
