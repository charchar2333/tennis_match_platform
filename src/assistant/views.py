"""校网球社赛事助手、单打排赛草案与请假调赛建议视图。主责：周启泰。对应 UC-18~20。"""
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from assistant.forms import AssistantChatForm, ReassignmentWorkflowForm, ScheduleWorkflowForm
from assistant.guardrails import GuardrailError, PromptInjectionBlocked, RateLimitExceeded
from assistant.llm import is_live_llm_configured
from assistant.models import AIAssistantLog, AIWorkflowDraft
from assistant.workflows import (
    WorkflowError,
    apply_workflow_draft,
    ask_tennis_assistant,
    discard_workflow_draft,
    generate_reassignment_draft,
    generate_schedule_draft,
    reassignment_revision,
    schedule_plan_revision,
    visible_workflow_drafts,
)
from audit.services import client_ip
from matches.leave_bridge import active_absent_user_ids
from matches.models import STAFF_ROLES, Fixture, Tournament
from org.models import Role
from org.permissions import require_role

ROLE_QUICK_PROMPTS = {
    Role.PLAYER: [
        "网球单打核心计分与平局决胜（抢七）规则是什么？",
        "目前有哪些开放报名的网球单打赛事？",
        "查看我的下一场比赛与报名安排",
        "我的请假审批进度怎么样？",
        "帮我起草一份周六下午专业课考试冲突的请假说明",
    ],
    Role.REFEREE: [
        "网球单打规则与场地使用说明有哪些？",
        "查看我的下一场执裁安排及可认领的主裁空缺场次",
        "我的请假审批结果出来了吗？",
        "帮我起草一份实验课冲突的裁判请假说明",
    ],
    Role.STAFF: [
        "查看当前待发布赛程草稿与获批请假待调赛场次",
        "目前有哪些网球单打赛事？",
        "校内网球场地使用说明与新手球拍装备建议是什么？",
    ],
    Role.MANAGER: [
        "查看当前待发布赛程草稿与获批请假待调赛场次",
        "目前有哪些网球单打赛事？",
        "网球社介绍与单打规则指南有哪些已核实内容？",
    ],
}

TOOL_LABELS = {
    "tennis_guide": "网球社指南（已核实公开资料）",
    "visible_tournaments": "网球单打赛事状态",
    "my_schedule": "本人赛程与办赛概况",
    "leave_status": "本人请假进度（本地只读）",
    "leave_draft": "本地请假文案草稿（未提交）",
}


def _select_pending_draft(request, drafts):
    pending = list(drafts.filter(status=AIWorkflowDraft.Status.PENDING).select_related("created_by"))
    selected_id = request.GET.get("draft")
    if selected_id is not None:
        selected = next((draft for draft in pending if str(draft.pk) == selected_id), None)
        if selected is None:
            raise Http404
        return pending, selected
    return pending, pending[0] if pending else None


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def assistant_workspace(request):
    form = AssistantChatForm(request.POST if request.method == "POST" else None)
    result = None
    error = ""
    blocked_banner = ""
    http_status = 200

    if request.method == "POST":
        raw_question = request.POST.get("question", "")
        try:
            result = ask_tennis_assistant(request.user, raw_question, ip=client_ip(request))
            result["tool_badges"] = [TOOL_LABELS.get(t, t) for t in result.get("tools_used", [])]
        except RateLimitExceeded as exc:
            error = str(exc)
            http_status = 429
        except PromptInjectionBlocked as exc:
            blocked_banner = str(exc)
            http_status = 400
        except GuardrailError as exc:
            error = str(exc)
            http_status = 400

    recent_logs = list(
        AIAssistantLog.objects.filter(user=request.user, endpoint="chat").order_by("-created_at", "-pk")[:6]
    )
    quick_prompts = ROLE_QUICK_PROMPTS.get(request.user.role, ROLE_QUICK_PROMPTS[Role.PLAYER])
    return render(
        request,
        "assistant/workspace.html",
        {
            "form": form,
            "result": result,
            "error": error,
            "blocked_banner": blocked_banner,
            "recent_logs": recent_logs,
            "quick_prompts": quick_prompts,
            "live_llm_ready": is_live_llm_configured(),
        },
        status=http_status,
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def schedule_workflow(request, pk):
    require_role(request.user, *STAFF_ROLES)
    tournament = get_object_or_404(Tournament, pk=pk, published=True)
    default_start = (timezone.localtime() + timedelta(days=1)).replace(
        hour=14, minute=0, second=0, microsecond=0
    )
    form = ScheduleWorkflowForm(
        request.POST if request.method == "POST" else None,
        initial={"start_time": default_start, "interval_minutes": 60, "courts_text": "一号场, 二号场"},
    )
    error = ""
    http_status = 200

    if request.method == "POST":
        if form.is_valid():
            try:
                draft = generate_schedule_draft(
                    request.user,
                    tournament,
                    form.cleaned_data,
                    ip=client_ip(request),
                )
            except RateLimitExceeded as exc:
                error = str(exc)
                http_status = 429
            except WorkflowError as exc:
                error = str(exc)
                http_status = 400
            else:
                messages.success(
                    request,
                    f"已生成单打排赛草案 #{draft.pk}，请核对对阵、时段与轮空信息后勾选保存。",
                )
                return redirect("assistant-schedule-workflow", pk=tournament.pk)
        else:
            http_status = 400

    drafts = visible_workflow_drafts(request.user).filter(
        tournament=tournament,
        workflow_type=AIWorkflowDraft.WorkflowType.SCHEDULE_PLAN,
    )
    pending_drafts, pending_draft = _select_pending_draft(request, drafts)
    if pending_draft and pending_draft.source_revision != schedule_plan_revision(tournament):
        pending_draft = None
        error = error or "报名名单、赛程或请假情况已变化，旧排赛草案已失效，请重新生成。"

    registration_count = tournament.registrations.filter(
        player__role=Role.PLAYER, player__is_active=True
    ).count()
    return render(
        request,
        "assistant/schedule_workflow.html",
        {
            "tournament": tournament,
            "form": form,
            "pending_draft": pending_draft,
            "revision": pending_draft.source_revision if pending_draft else "",
            "drafts": list(drafts.select_related("created_by")[:6]),
            "pending_drafts": pending_drafts,
            "registration_count": registration_count,
            "error": error,
        },
        status=http_status,
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def reassignment_workflow(request, fixture_pk):
    require_role(request.user, *STAFF_ROLES)
    fixture = get_object_or_404(
        Fixture.objects.select_related("tournament", "player_a", "player_b", "referee"),
        pk=fixture_pk,
        tournament__published=True,
    )
    form = ReassignmentWorkflowForm(request.POST if request.method == "POST" else None)
    error = ""
    http_status = 200

    if request.method == "POST":
        if form.is_valid():
            try:
                draft = generate_reassignment_draft(
                    request.user,
                    fixture,
                    allow_player_substitute=form.cleaned_data.get("allow_player_substitute", True),
                    ip=client_ip(request),
                )
            except RateLimitExceeded as exc:
                error = str(exc)
                http_status = 429
            except WorkflowError as exc:
                error = str(exc)
                http_status = 400
            else:
                messages.success(
                    request,
                    f"已生成调赛建议 #{draft.pk}，请对比新旧安排差异后选择一套方案确认生效。",
                )
                return redirect("assistant-reassignment-workflow", fixture_pk=fixture.pk)
        else:
            http_status = 400

    absent_ids = active_absent_user_ids(fixture)
    absent_labels = []
    if fixture.player_a_id in absent_ids:
        absent_labels.append(f"选手 {fixture.player_a.username}")
    if fixture.player_b_id in absent_ids:
        absent_labels.append(f"选手 {fixture.player_b.username}")
    if fixture.referee_id and fixture.referee_id in absent_ids:
        absent_labels.append(f"主裁 {fixture.referee.username}")

    drafts = visible_workflow_drafts(request.user).filter(
        target_fixture=fixture,
        workflow_type=AIWorkflowDraft.WorkflowType.LEAVE_REASSIGNMENT,
    )
    pending_drafts, pending_draft = _select_pending_draft(request, drafts)
    if pending_draft and pending_draft.source_revision != reassignment_revision(fixture, absent_ids):
        pending_draft = None
        error = error or "比赛安排或请假情况已变化，旧调赛建议已失效，请重新核对并生成。"

    return render(
        request,
        "assistant/reassignment_workflow.html",
        {
            "fixture": fixture,
            "tournament": fixture.tournament,
            "form": form,
            "absent_labels": absent_labels,
            "revision": pending_draft.source_revision if pending_draft else "",
            "pending_draft": pending_draft,
            "drafts": list(drafts.select_related("created_by")[:6]),
            "pending_drafts": pending_drafts,
            "error": error,
        },
        status=http_status,
    )


@never_cache
@login_required
@require_POST
def draft_apply(request, pk):
    require_role(request.user, *STAFF_ROLES)
    draft = get_object_or_404(
        visible_workflow_drafts(request.user).select_related("tournament", "target_fixture"),
        pk=pk,
    )
    selected = request.POST.getlist("selected_indices")
    try:
        outcome = apply_workflow_draft(
            request.user,
            draft,
            selected,
            request.POST,
            ip=client_ip(request),
        )
    except WorkflowError as exc:
        return render(
            request,
            "matches/error.html",
            {"tournament": draft.tournament, "message": str(exc)},
            status=400,
        )
    if draft.workflow_type == AIWorkflowDraft.WorkflowType.SCHEDULE_PLAN:
        messages.success(
            request,
            f"已将所勾选的 {outcome['count']} 场保存为赛程草稿，请核对后逐场发布赛程。",
        )
        return redirect("tournament-detail", pk=draft.tournament_id)
    messages.success(request, f"已采纳调赛建议，第 #{outcome['fixture_id']} 场调整已生效。")
    return redirect("tournament-detail", pk=draft.tournament_id)


@never_cache
@login_required
@require_POST
def draft_discard(request, pk):
    require_role(request.user, *STAFF_ROLES)
    draft = get_object_or_404(visible_workflow_drafts(request.user).select_related("tournament"), pk=pk)
    try:
        discard_workflow_draft(request.user, draft, request.POST, ip=client_ip(request))
    except WorkflowError as exc:
        return render(
            request,
            "matches/error.html",
            {"tournament": draft.tournament, "message": str(exc)},
            status=400,
        )
    messages.success(request, f"已放弃草案 #{draft.pk}，未写入任何场次。")
    if draft.workflow_type == AIWorkflowDraft.WorkflowType.LEAVE_REASSIGNMENT and draft.target_fixture_id:
        return redirect("assistant-reassignment-workflow", fixture_pk=draft.target_fixture_id)
    return redirect("assistant-schedule-workflow", pk=draft.tournament_id)
