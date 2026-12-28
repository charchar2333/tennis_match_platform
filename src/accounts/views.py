"""登录、退出与修改口令页面。主责：李哲。"""
from django.contrib import messages
from django.contrib.auth import logout as end_session, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from accounts.forms import PasswordChangeForm, PlayerRegistrationForm, SendCodeForm
from accounts.models import CampusRegistration
from accounts.verification import send_registration_code, verify_registration_code
from accounts.services import PasswordChangeError, change_password, login_with_policy
from audit.services import client_ip, record
from org.models import Role, User


@never_cache
@sensitive_post_parameters("password1", "password2", "code")
@require_http_methods(["GET", "POST"])
def register_view(request):
    if request.user.is_authenticated:
        return redirect("home")
    ip = client_ip(request)
    if request.POST.get("action") == "send_code":
        delivery = SendCodeForm(request.POST)
        if delivery.is_valid():
            info, status = send_registration_code(delivery.cleaned_data["email"], ip)
        else:
            info, status = delivery.errors["email"][0], 400
        if request.headers.get("Accept") == "application/json":
            return JsonResponse({"message": info}, status=status)
        form = PlayerRegistrationForm(initial={"email": request.POST.get("email", "")})
        return render(request, "accounts/register.html", {"form": form, "info": info}, status=status)
    form = PlayerRegistrationForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        email = form.cleaned_data["email"]
        try:
            with transaction.atomic():
                if not verify_registration_code(email, form.cleaned_data["code"]):
                    record(action="registration_code_invalid", ip=ip)
                    form.add_error("code", "验证码错误、已失效或尝试次数已达上限，请重新获取。")
                else:
                    player = form.save(commit=False)
                    player.role = Role.PLAYER
                    player.save(force_insert=True)
                    CampusRegistration.objects.filter(pk=email).update(
                        user=player, digest="", attempts=0, sent_at=None,
                    )
                    record(
                        actor=player, action="account_register", ip=ip,
                        target=f"用户 #{player.pk}", after=player.role,
                    )
        except IntegrityError:
            if not User.objects.filter(username=form.cleaned_data["username"]).exists():
                raise
            form.add_error("username", "该昵称已被使用，请换一个。")
        else:
            if not form.errors:
                messages.success(request, "选手账号已创建，请使用校园邮箱和口令登录。请假前需由管理人员分配工作组。")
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
