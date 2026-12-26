"""请假的请求入口。主责：卢杨鹏。"""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, OuterRef, Q
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_safe

from audit.services import client_ip
from leave.models import LeaveNotification, LeaveRequest, LeaveStatus
from leave.services import (
    BLOCKING_STATUSES, WORK_GROUP_REQUIRED, LeaveError, decide_leave, submit_leave, visible_leave, visible_leaves,
)
from matches.models import Fixture
from org.models import Role


def _submit(request):
    raw_choice = request.POST.get("fixture_id", "")
    raw_id, separator, revision = raw_choice.partition(":")
    expected_revision = revision if separator else None
    if separator and (len(revision) != 64 or any(c not in "0123456789abcdef" for c in revision)):
        raise LeaveError("场次选项无效，请刷新后重试")
    try:
        fixture_id = forms.IntegerField(min_value=1, max_value=2**63 - 1).clean(
            raw_id,
        )
    except ValidationError:
        fixture = None
    else:
        fixture = Fixture.objects.filter(pk=fixture_id).first()
    return submit_leave(
        request.user, fixture, request.POST.get("reason", ""), request.POST, client_ip(request),
        expected_revision=expected_revision,
    )


def _decide(request, pk):
    leave = visible_leave(request.user, pk)
    if leave is None:
        raise Http404
    return decide_leave(
        request.user,
        leave,
        request.POST.get("action", ""),
        request.POST.get("reject_reason", ""),
        request.POST,
        client_ip(request),
    )


@never_cache
@login_required
@require_GET
def detail(request, pk):
    leave = visible_leave(request.user, pk)
    if leave is None:
        raise Http404
    data = {
        "id": leave.id, "status": leave.status, "reason": leave.reason,
        "fixture_id": leave.fixture_id, "original_start": leave.original_start,
        "original_role": leave.original_role, "snapshot_inferred": leave.snapshot_inferred,
    }
    if leave.status == LeaveStatus.REJECTED:
        data["reject_reason"] = leave.reject_reason
    return JsonResponse(data)


@never_cache
@login_required
@require_POST
def submit_view(request):
    try:
        leave = _submit(request)
    except LeaveError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"id": leave.id, "status": leave.status})


@never_cache
@login_required
@require_POST
def decide_view(request, pk):
    try:
        leave = _decide(request, pk)
    except PermissionDenied as exc:
        return JsonResponse({"error": str(exc)}, status=403)
    except LeaveError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"id": leave.id, "status": leave.status})


def _render_workspace(request, *, status=200, error=""):
    user = request.user
    can_apply = user.role in {Role.PLAYER, Role.REFEREE}
    can_review = user.role == Role.MANAGER and user.work_group_id is not None
    group_message = WORK_GROUP_REQUIRED if can_apply and user.work_group_id is None else ""
    fixtures = Fixture.objects.filter(schedule_published=True, result_published=False).select_related(
        "tournament", "player_a", "player_b",
    ).order_by("scheduled_at", "pk")
    if group_message:
        fixtures = fixtures.none()
    elif user.role == Role.PLAYER:
        fixtures = fixtures.filter(Q(player_a=user) | Q(player_b=user))
    elif user.role == Role.REFEREE:
        fixtures = fixtures.filter(referee=user)
    else:
        fixtures = fixtures.none()

    active_requests = LeaveRequest.objects.filter(
        Q(original_start=OuterRef("scheduled_at"))
        | Q(original_start__isnull=True, fixture__scheduled_at__isnull=True),
        applicant=user, fixture_id=OuterRef("pk"), status__in=BLOCKING_STATUSES,
    )
    fixtures = fixtures.exclude(Exists(active_requests))

    visible = visible_leaves(user)
    rows = visible.select_related("applicant", "fixture__tournament").order_by("-pk")
    pending = rows.filter(status=LeaveStatus.PENDING).exclude(applicant=user).order_by("pk") if can_review else rows.none()
    notifications = LeaveNotification.objects.filter(
        recipient=user, leave_request__in=visible,
    ).select_related("leave_request__fixture__tournament").order_by("-pk")[:20]
    return render(request, "leave/workspace.html", {
        "can_apply": can_apply,
        "can_review": can_review,
        "group_message": group_message,
        "fixtures": fixtures,
        "my_leaves": rows.filter(applicant=user),
        "pending": pending,
        "notifications": notifications,
        "error": error,
    }, status=status)


@never_cache
@login_required
@require_safe
def workspace(request):
    return _render_workspace(request)


@never_cache
@login_required
@require_POST
def apply_view(request):
    try:
        _submit(request)
    except LeaveError as exc:
        return _render_workspace(request, status=400, error=str(exc))
    messages.success(request, "请假申请已提交")
    return redirect("leave-workspace")


@never_cache
@login_required
@require_POST
def review_view(request, pk):
    try:
        leave = _decide(request, pk)
    except LeaveError as exc:
        return _render_workspace(request, status=400, error=str(exc))
    messages.success(request, f"请假单 #{leave.pk} {leave.get_status_display()}")
    return redirect("leave-workspace")
