"""赛事公告浏览与管理入口。主责：周启泰。对应 UC-06、UC-07、A03。"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from audit.services import client_ip
from matches.models import STAFF_ROLES, Tournament
from notice.forms import AnnouncementForm
from notice.models import Announcement, AnnouncementStatus
from notice.services import (
    AnnouncementError,
    DirectAnnouncementStatusError,
    create_and_publish_announcement,
    edit_announcement,
    reject_target_status,
    visible_announcements,
    withdraw_announcement,
)
from org.permissions import require_role


@never_cache
@login_required
@require_safe
def notice_list(request):
    can_manage = request.user.role in STAFF_ROLES
    status_filter = AnnouncementStatus.PUBLISHED
    if can_manage:
        requested = request.GET.get("status", "all")
        status_filter = (
            requested
            if requested in {"all", AnnouncementStatus.PUBLISHED, AnnouncementStatus.WITHDRAWN}
            else "all"
        )
    announcements = visible_announcements(
        request.user,
        status_filter if can_manage else AnnouncementStatus.PUBLISHED,
    )
    return render(
        request,
        "notice/list.html",
        {
            "announcements": announcements,
            "can_manage": can_manage,
            "status_filter": status_filter,
        },
    )


@never_cache
@login_required
@require_safe
def notice_detail(request, pk):
    # 普通读者仅能访问已发布公告，未发布/已撤回一律返回 404；管理端查看已撤回记录亦不渲染正文（A03）。
    announcement = get_object_or_404(visible_announcements(request.user), pk=pk)
    return render(
        request,
        "notice/detail.html",
        {
            "announcement": announcement,
            "can_manage": request.user.role in STAFF_ROLES,
            "is_withdrawn": announcement.status == AnnouncementStatus.WITHDRAWN,
        },
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def notice_create(request):
    require_role(request.user, *STAFF_ROLES)
    initial = {}
    preselect = request.GET.get("tournament", "").strip()
    if preselect.isdigit() and Tournament.objects.filter(pk=int(preselect), published=True).exists():
        initial["tournament"] = int(preselect)
    form = AnnouncementForm(request.POST if request.method == "POST" else None, initial=initial)
    if request.method == "POST":
        try:
            reject_target_status(request.POST)
        except DirectAnnouncementStatusError as exc:
            form.add_error(None, str(exc))
        else:
            if form.is_valid():
                try:
                    announcement = create_and_publish_announcement(
                        request.user,
                        form.cleaned_data["title"],
                        form.cleaned_data["body"],
                        tournament=form.cleaned_data.get("tournament"),
                        payload=request.POST,
                        ip=client_ip(request),
                    )
                except AnnouncementError as exc:
                    form.add_error(None, str(exc))
                else:
                    messages.success(request, "赛事公告已发布。")
                    return redirect("notice-detail", pk=announcement.pk)
    return render(
        request,
        "notice/form.html",
        {
            "form": form,
            "title": "发布赛事公告",
            "submit_label": "确认发布",
            "announcement": None,
        },
        status=400 if form.is_bound else 200,
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def notice_edit(request, pk):
    require_role(request.user, *STAFF_ROLES)
    announcement = get_object_or_404(
        Announcement.objects.select_related("author", "tournament"), pk=pk
    )
    if announcement.status == AnnouncementStatus.WITHDRAWN:
        return render(
            request,
            "notice/detail.html",
            {
                "announcement": announcement,
                "can_manage": True,
                "is_withdrawn": True,
                "error": "该公告已撤回，不能继续编辑。",
            },
            status=400,
        )
    form = AnnouncementForm(
        request.POST if request.method == "POST" else None,
        initial={
            "title": announcement.title,
            "tournament": announcement.tournament_id,
            "body": announcement.body,
        },
    )
    if request.method == "POST":
        try:
            reject_target_status(request.POST)
        except DirectAnnouncementStatusError as exc:
            form.add_error(None, str(exc))
        else:
            if form.is_valid():
                try:
                    announcement = edit_announcement(
                        request.user,
                        announcement,
                        form.cleaned_data["title"],
                        form.cleaned_data["body"],
                        tournament=form.cleaned_data.get("tournament"),
                        payload=request.POST,
                        ip=client_ip(request),
                    )
                except AnnouncementError as exc:
                    form.add_error(None, str(exc))
                else:
                    messages.success(request, "公告内容已更新。")
                    return redirect("notice-detail", pk=announcement.pk)
    return render(
        request,
        "notice/form.html",
        {
            "form": form,
            "title": "编辑赛事公告",
            "submit_label": "保存修改",
            "announcement": announcement,
        },
        status=400 if form.is_bound else 200,
    )


@never_cache
@login_required
@require_POST
def notice_withdraw(request, pk):
    require_role(request.user, *STAFF_ROLES)
    announcement = get_object_or_404(
        Announcement.objects.select_related("author", "tournament"), pk=pk
    )
    try:
        announcement = withdraw_announcement(
            request.user,
            announcement,
            payload=request.POST,
            ip=client_ip(request),
        )
    except AnnouncementError as exc:
        return render(
            request,
            "notice/detail.html",
            {
                "announcement": announcement,
                "can_manage": True,
                "is_withdrawn": announcement.status == AnnouncementStatus.WITHDRAWN,
                "error": str(exc),
            },
            status=400,
        )
    messages.success(request, "公告已撤回，读者与原链接不再展示正文。")
    if request.POST.get("return_to") == "list":
        return redirect("notice-list")
    return redirect("notice-detail", pk=announcement.pk)
