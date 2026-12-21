"""工作组、人员档案维护与角色分配请求入口。主责：曾子恒。"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from audit.services import client_ip
from org.forms import MemberCreateForm, MemberUpdateForm, WorkGroupForm
from org.models import Role, User, WorkGroup
from org.permissions import require_manager
from org.services import (
    OrgError,
    RoleAssignmentError,
    assign_role,
    create_member,
    create_work_group,
    delete_member,
    delete_work_group,
    reject_multiple_work_groups,
    update_member,
    update_work_group,
)


def _render_workspace(request, *, status=200, error="", group_form=None):
    groups = list(WorkGroup.objects.annotate(member_count=Count("members")).order_by("name", "pk"))
    members = User.objects.select_related("work_group").order_by("pk")

    selected_group = ""
    raw_group = request.GET.get("group", "").strip()
    if raw_group.isdigit():
        selected_group = raw_group
        members = members.filter(work_group_id=int(raw_group))

    selected_role = ""
    raw_role = request.GET.get("role", "").strip()
    if raw_role in Role.values:
        selected_role = raw_role
        members = members.filter(role=raw_role)

    return render(
        request,
        "org/workspace.html",
        {
            "groups": groups,
            "members": members,
            "roles": Role.choices,
            "selected_group": selected_group,
            "selected_role": selected_role,
            "group_form": group_form or WorkGroupForm(),
            "error": error,
        },
        status=status,
    )


@never_cache
@login_required
@require_safe
def org_workspace(request):
    require_manager(request.user)
    return _render_workspace(request)


@never_cache
@login_required
@require_POST
def org_group_create(request):
    require_manager(request.user)
    form = WorkGroupForm(request.POST)
    if form.is_valid():
        try:
            group = create_work_group(
                request.user,
                form.cleaned_data["name"],
                ip=client_ip(request),
            )
        except OrgError as exc:
            form.add_error("name", str(exc))
            return _render_workspace(request, status=400, error=str(exc), group_form=form)
        messages.success(request, f"已新增工作组「{group.name}」。")
        return redirect("org-workspace")
    first_error = next(iter(form.errors.get("name", ["请填写有效的工作组名称"])))
    return _render_workspace(request, status=400, error=first_error, group_form=form)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def org_group_edit(request, pk):
    require_manager(request.user)
    group = get_object_or_404(WorkGroup, pk=pk)
    form = WorkGroupForm(
        request.POST if request.method == "POST" else None,
        initial={"name": group.name},
    )
    if form.is_valid():
        try:
            group = update_work_group(
                request.user,
                group,
                form.cleaned_data["name"],
                ip=client_ip(request),
            )
        except OrgError as exc:
            form.add_error("name", str(exc))
        else:
            messages.success(request, f"工作组已重命名为「{group.name}」。")
            return redirect("org-workspace")
    return render(
        request,
        "org/group_form.html",
        {"form": form, "group": group},
        status=400 if form.is_bound else 200,
    )


@never_cache
@login_required
@require_POST
def org_group_delete(request, pk):
    require_manager(request.user)
    group = get_object_or_404(WorkGroup, pk=pk)
    group_name = group.name
    try:
        delete_work_group(request.user, group, ip=client_ip(request))
    except OrgError as exc:
        return _render_workspace(request, status=400, error=str(exc))
    messages.success(request, f"已删除工作组「{group_name}」。")
    return redirect("org-workspace")


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def org_member_create(request):
    require_manager(request.user)
    form = MemberCreateForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        try:
            reject_multiple_work_groups(request.POST)
        except OrgError as exc:
            form.add_error("work_group", str(exc))
        else:
            if form.is_valid():
                try:
                    member = create_member(
                        request.user,
                        form.cleaned_data["username"],
                        form.cleaned_data["work_group"],
                        form.cleaned_data["role"],
                        form.cleaned_data["password"],
                        payload=request.POST,
                        ip=client_ip(request),
                    )
                except OrgError as exc:
                    form.add_error(None, str(exc))
                else:
                    messages.success(request, f"人员「{member.username}」已建档。")
                    return redirect("org-workspace")
    return render(
        request,
        "org/member_form.html",
        {
            "form": form,
            "title": "新建人员档案",
            "submit_label": "创建人员",
            "member": None,
        },
        status=400 if form.is_bound else 200,
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def org_member_edit(request, pk):
    require_manager(request.user)
    member = get_object_or_404(User.objects.select_related("work_group"), pk=pk)
    form = MemberUpdateForm(
        request.POST if request.method == "POST" else None,
        initial={
            "username": member.username,
            "work_group": member.work_group_id,
            "role": member.role,
        },
    )
    if request.method == "POST":
        try:
            reject_multiple_work_groups(request.POST)
        except OrgError as exc:
            form.add_error("work_group", str(exc))
        else:
            if form.is_valid():
                try:
                    member = update_member(
                        request.user,
                        member,
                        form.cleaned_data["username"],
                        form.cleaned_data["work_group"],
                        form.cleaned_data["role"],
                        payload=request.POST,
                        ip=client_ip(request),
                    )
                except OrgError as exc:
                    form.add_error(None, str(exc))
                else:
                    messages.success(request, f"已更新人员「{member.username}」的档案。")
                    return redirect("org-workspace")
    return render(
        request,
        "org/member_form.html",
        {
            "form": form,
            "title": f"编辑人员：{member.username}",
            "submit_label": "保存修改",
            "member": member,
        },
        status=400 if form.is_bound else 200,
    )


@never_cache
@login_required
@require_POST
def org_member_delete(request, pk):
    require_manager(request.user)
    member = get_object_or_404(User.objects.select_related("work_group"), pk=pk)
    username = member.username
    try:
        delete_member(request.user, member, ip=client_ip(request))
    except OrgError as exc:
        return _render_workspace(request, status=400, error=str(exc))
    messages.success(request, f"已删除人员「{username}」。")
    return redirect("org-workspace")


@never_cache
@login_required
@require_POST
def assign_role_view(request, pk):
    return_to_org = request.POST.get("return_to") == "org"
    try:
        require_manager(request.user)
    except PermissionDenied as exc:
        if return_to_org:
            raise
        return JsonResponse({"error": str(exc)}, status=403)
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
        if return_to_org:
            raise
        return JsonResponse({"error": str(exc)}, status=403)
    except RoleAssignmentError as exc:
        if return_to_org:
            return _render_workspace(request, status=400, error=str(exc))
        return JsonResponse({"error": str(exc)}, status=400)
    if return_to_org:
        messages.success(
            request,
            f"已将「{target.username}」的角色调整为{target.get_role_display()}。",
        )
        return redirect("org-workspace")
    return JsonResponse({"id": target.id, "role": target.role})
