"""AI 助手工作台与智能排赛/请假调赛视图入口。"""
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from assistant.forms import AssistantChatForm, ScheduleWorkflowForm
from assistant.guardrails import GuardrailError, PromptInjectionBlocked, RateLimitExceeded
from assistant.llm import is_live_llm_configured
from assistant.models import AIAssistantLog, AIWorkflowDraft
from assistant.workflows import (
    WorkflowError,
    apply_workflow_draft,
    ask_campus_assistant,
    discard_workflow_draft,
    generate_reassignment_draft,
    generate_schedule_draft,
)
from audit.services import client_ip
from matches.models import STAFF_ROLES, Fixture, Tournament
from matches.views import _fixture_revision
from org.models import Role
from org.permissions import require_role

ROLE_QUICK_PROMPTS = {
    Role.PLAYER: [
        "匹克球零基础怎么入门？需要准备什么装备？",
        "目前有哪些开放报名的校园赛事？",
        "查看我的报名记录和近期赛程安排",
        "帮我起草一段周六下午专业课考试冲突的请假说明",
    ],
    Role.REFEREE: [
        "羽毛球单打核心计分规则是什么？",
        "查看我的执裁安排和当前可认领的空缺场次",
        "帮我起草一段实验课时间冲突的裁判请假说明",
        "校内各个运动项目分别在哪些场地开展？",
    ],
    Role.STAFF: [
        "查看目前待发布赛程和获批请假待调赛场次统计",
        "目前有哪些正在进行的校园赛事？",
        "乒乓球和网球的新手装备建议分别是什么？",
        "篮球单挑 1v1 的核心规则与场地分布是什么？",
    ],
    Role.MANAGER: [
        "查看目前待发布赛程和获批请假待调赛场次统计",
        "列出所有校园运动项目的场地与社团概览",
        "目前全平台有哪些可见赛事？",
        "匹克球的计分规则和校内场地在哪里？",
    ],
}

TOOL_LABELS = {
    "sports_guide": "运动百科检索（只读）",
    "visible_tournaments": "可见赛事查询 catalog(user)",
    "my_schedule": "个人赛程/执裁/统计查询 visible_to(user)",
    "leave_draft": "本人场次请假文案起草（只读不写库）",
}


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
            result = ask_campus_assistant(request.user, raw_question, ip=client_ip(request))
        except RateLimitExceeded as exc:
            error = str(exc)
            http_status = 429
        except PromptInjectionBlocked as exc:
            blocked_banner = str(exc)
            http_status = 400
        except GuardrailError as exc:
            error = str(exc)
            http_status = 400
        else:
            form = AssistantChatForm()

    # Strictly isolate chat history to request.user only.
    history = list(
        AIAssistantLog.objects.filter(user=request.user, endpoint="chat")
        .order_by("-created_at", "-pk")[:12]
    )
    for item in history:
        item.tool_badges = [
            TOOL_LABELS.get(code, code)
            for code in item.tools_used.split(",")
            if code
        ]

    if result is not None:
        result["tool_badges"] = [TOOL_LABELS.get(code, code) for code in result["tools_used"]]

    return render(
        request,
        "assistant/workspace.html",
        {
            "form": form,
            "result": result,
            "error": error,
            "blocked_banner": blocked_banner,
            "history": history,
            "quick_prompts": ROLE_QUICK_PROMPTS.get(request.user.role, ROLE_QUICK_PROMPTS[Role.PLAYER]),
            "live_llm_ready": is_live_llm_configured(),
            "scope_label": f"{request.user.username}（{request.user.get_role_display()}）",
        },
        status=http_status,
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def schedule_workflow(request, pk):
    require_role(request.user, *STAFF_ROLES)
    tournament = get_object_or_404(Tournament.objects.select_related("host_club"), pk=pk, published=True)
    default_start = timezone.localtime(
        max(tournament.signup_end + timedelta(hours=1), timezone.now() + timedelta(hours=2))
    ).replace(minute=0, second=0, microsecond=0)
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
                messages.success(request, f"已生成 AI 排赛草案 #{draft.pk}，请人工核对勾选后确认落库。")
                return redirect("assistant-schedule-workflow", pk=tournament.pk)
        else:
            http_status = 400

    drafts = list(
        AIWorkflowDraft.objects.filter(
            tournament=tournament,
            workflow_type=AIWorkflowDraft.WorkflowType.SCHEDULE_PLAN,
        )
        .select_related("created_by")
        .order_by("-created_at", "-pk")[:8]
    )
    pending_draft = next((d for d in drafts if d.status == AIWorkflowDraft.Status.PENDING), None)
    registration_count = tournament.registrations.count()

    return render(
        request,
        "assistant/schedule_workflow.html",
        {
            "tournament": tournament,
            "form": form,
            "error": error,
            "pending_draft": pending_draft,
            "drafts": drafts,
            "registration_count": registration_count,
            "live_llm_ready": is_live_llm_configured(),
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
    error = ""
    http_status = 200

    if request.method == "POST":
        try:
            draft = generate_reassignment_draft(request.user, fixture, ip=client_ip(request))
        except RateLimitExceeded as exc:
            error = str(exc)
            http_status = 429
        except WorkflowError as exc:
            error = str(exc)
            http_status = 400
        else:
            messages.success(request, f"已生成请假调赛建议草案 #{draft.pk}，请选择一套方案确认执行。")
            return redirect("assistant-reassignment-workflow", fixture_pk=fixture.pk)

    drafts = list(
        AIWorkflowDraft.objects.filter(
            target_fixture=fixture,
            workflow_type=AIWorkflowDraft.WorkflowType.LEAVE_REASSIGNMENT,
        )
        .select_related("created_by")
        .order_by("-created_at", "-pk")[:6]
    )
    pending_draft = next((d for d in drafts if d.status == AIWorkflowDraft.Status.PENDING), None)
    if pending_draft is None and request.method == "GET" and not fixture.result_published:
        # Auto-display existing drafts or let staff click generate button; never auto-write on GET (safe method).
        pass

    return render(
        request,
        "assistant/reassignment_workflow.html",
        {
            "fixture": fixture,
            "tournament": fixture.tournament,
            "revision": _fixture_revision(fixture),
            "pending_draft": pending_draft,
            "drafts": drafts,
            "error": error,
            "live_llm_ready": is_live_llm_configured(),
        },
        status=http_status,
    )


@never_cache
@login_required
@require_POST
def draft_apply(request, pk):
    require_role(request.user, *STAFF_ROLES)
    draft = get_object_or_404(
        AIWorkflowDraft.objects.select_related("tournament", "target_fixture"),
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
            f"已确认落库 {outcome['count']} 场赛程草稿，请前往排赛管理核对并发布。",
        )
        return redirect("tournament-detail", pk=draft.tournament_id)
    messages.success(request, f"已采纳调赛方案，第 #{outcome['fixture_id']} 场调整已生效。")
    return redirect("tournament-detail", pk=draft.tournament_id)


@never_cache
@login_required
@require_POST
def draft_discard(request, pk):
    require_role(request.user, *STAFF_ROLES)
    draft = get_object_or_404(AIWorkflowDraft.objects.select_related("tournament"), pk=pk)
    try:
        discard_workflow_draft(request.user, draft, request.POST, ip=client_ip(request))
    except WorkflowError as exc:
        return render(
            request,
            "matches/error.html",
            {"tournament": draft.tournament, "message": str(exc)},
            status=400,
        )
    messages.success(request, f"已放弃 AI 草案 #{draft.pk}。")
    if draft.workflow_type == AIWorkflowDraft.WorkflowType.LEAVE_REASSIGNMENT and draft.target_fixture_id:
        return redirect("assistant-reassignment-workflow", fixture_pk=draft.target_fixture_id)
    return redirect("assistant-schedule-workflow", pk=draft.tournament_id)
