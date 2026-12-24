"""登录、退出与修改口令页面。主责：李哲。"""
from django.contrib import messages
from django.contrib.auth import logout as end_session, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods, require_POST

from accounts.forms import PasswordChangeForm, PlayerRegistrationForm
from accounts.services import PasswordChangeError, change_password, login_with_policy
from audit.services import client_ip, record
from org.models import Role, User


@never_cache
@require_http_methods(["GET", "POST"])
def register_view(request):
    if request.user.is_authenticated:
        return redirect("home")
    form = PlayerRegistrationForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        player = form.save(commit=False)
        player.role = Role.PLAYER
        try:
            with transaction.atomic():
                player.save(force_insert=True)
                record(
                    actor=player, action="account_register", ip=client_ip(request),
                    target=f"用户 #{player.pk}", after=player.role,
                )
        except IntegrityError:
            if not User.objects.filter(username=player.username).exists():
                raise
            form.add_error("username", "该用户名已被使用，请换一个。")
        else:
            messages.success(request, "选手账号已创建，请登录。申请请假前需由管理人员分配工作组。")
            return redirect("login")
    return render(request, "accounts/register.html", {"form": form}, status=400 if form.is_bound else 200)


@never_cache
@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def login_view(request):
    if request.user.is_authenticated:
        return redirect("home")
    next_url = request.POST.get("next", request.GET.get("next", "")).strip()
    if not (next_url.startswith("/") and url_has_allowed_host_and_scheme(next_url, allowed_hosts=set())):
        next_url = ""
    message = ""
    username = ""
    if request.method == "POST":
        username = request.POST.get("username", "")
        result = login_with_policy(request, username, request.POST.get("password", ""))
        if result.ok:
            return redirect(next_url or "home")
        message = result.message
        if len(username) > User._meta.get_field("username").max_length:
            username = ""
    return render(
        request,
        "accounts/login.html",
        {"message": message, "username": username, "next": next_url},
    )


@login_required
@require_POST
def logout_view(request):
    user = request.user
    ip = client_ip(request)
    end_session(request)
    record(actor=user, action="logout", ip=ip)
    return redirect("login")


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def password_change_view(request):
    form = PasswordChangeForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            change_password(
                request.user,
                form.cleaned_data["old_password"],
                form.cleaned_data["new_password"],
                confirm_password=form.cleaned_data["confirm_password"],
                ip=client_ip(request),
            )
        except PasswordChangeError as exc:
            form.add_error(None, str(exc))
        else:
            update_session_auth_hash(request, request.user)
            messages.success(request, "口令已修改，旧口令立即失效。")
            return redirect("home")
    return render(
        request,
        "accounts/password_change.html",
        {"form": form},
        status=400 if form.is_bound else 200,
    )
