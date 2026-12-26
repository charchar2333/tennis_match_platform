"""工作组和人员档案的管理入口，以及兼容的角色分配 API。"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from audit.services import client_ip
from org.forms import MemberCreateForm, MemberEditForm, MemberRoleForm, WorkGroupForm
from org.models import User, WorkGroup
from org.permissions import require_manager
from org.services import (
    OrganizationError, RoleAssignmentError, assign_role, create_member, delete_group, delete_member, save_group,
    update_member,
)


@never_cache
@login_required
@require_safe
def workspace(request):
    require_manager(request.user)
    members = User.objects.select_related("work_group").order_by("username", "pk")
    search = request.GET.get("q", "").strip()[:150]
    if search:
        members = members.filter(Q(username__icontains=search) | Q(first_name__icontains=search))
    return render(request, "org/workspace.html", {
        "groups": WorkGroup.objects.annotate(member_count=Count("members")).order_by("name"),
        "members": members, "search": search,
    })


def _save_form(request, form, title, operation, target=None):
    if form.is_bound and form.is_valid():
        try:
            operation(form.cleaned_data)
        except OrganizationError as exc:
            form.add_error(exc.field, str(exc))
        except RoleAssignmentError as exc:
            form.add_error(None, str(exc))
        except IntegrityError:
            form.add_error(None, "资料已变化，请返回列表核对后重试。")
        else:
            messages.success(request, "已保存。")
            return redirect("org-workspace")
    return render(request, "org/form.html", {"title": title, "form": form, "target": target},
                  status=400 if form.is_bound else 200)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def group_form(request, pk=None):
    require_manager(request.user)
    group = get_object_or_404(WorkGroup, pk=pk) if pk is not None else None
    form = WorkGroupForm(request.POST if request.method == "POST" else None,
                         initial={"name": group.name} if group else None)
    return _save_form(request, form, "更名工作组" if group else "新增工作组",
                      lambda data: save_group(request.user, data["name"], client_ip(request), group_id=pk), group)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def member_create(request):
    require_manager(request.user)
    form = MemberCreateForm(request.POST if request.method == "POST" else None)
    return _save_form(request, form, "新增人员",
                      lambda data: create_member(request.user, data, client_ip(request)))


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def member_edit(request, pk):
    require_manager(request.user)
    member = get_object_or_404(User, pk=pk)
    form = MemberEditForm(request.POST if request.method == "POST" else None, initial={
        "username": member.username, "first_name": member.first_name, "work_group": member.work_group_id,
        "original_group": member.work_group_id or 0, "is_active": member.is_active,
    })
    return _save_form(request, form, "编辑人员档案",
                      lambda data: update_member(request.user, member.pk, data, client_ip(request)), member)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def member_role(request, pk):
    require_manager(request.user)
    member = get_object_or_404(User, pk=pk)
    form = MemberRoleForm(request.POST if request.method == "POST" else None,
                          initial={"new_role": member.role, "original_role": member.role})

    def change_role(data):
        if member.role != data["original_role"]:
            raise RoleAssignmentError("目标角色已变化，请返回人员列表重新核对。")
        if member.role != data["new_role"]:
            assign_role(request.user, member, data["new_role"], request.POST, client_ip(request))

    return _save_form(request, form, "分配角色", change_role, member)


def _confirm_delete(request, title, target, operation):
    error = ""
    if request.method == "POST":
        try:
            operation(request.user, target.pk, client_ip(request))
        except OrganizationError as exc:
            error = str(exc)
        else:
            messages.success(request, "已删除。")
            return redirect("org-workspace")
    return render(request, "org/confirm_delete.html", {"title": title, "target": target, "error": error},
                  status=400 if error else 200)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def group_delete(request, pk):
    require_manager(request.user)
    return _confirm_delete(request, "删除空工作组", get_object_or_404(WorkGroup, pk=pk), delete_group)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def member_delete(request, pk):
    require_manager(request.user)
    return _confirm_delete(request, "删除人员档案", get_object_or_404(User, pk=pk), delete_member)


@login_required
@require_POST
def assign_role_view(request, pk):
    try:
        require_manager(request.user)
        target = User.objects.filter(pk=pk).first()
        if target is None:
            raise Http404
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
