"""登录、退出与修改口令页面。主责：李哲。"""
from django.contrib import messages
from django.contrib.auth import logout as end_session, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from accounts.forms import PasswordChangeForm
from accounts.services import PasswordChangeError, change_password, login_with_policy
from audit.services import client_ip, record


def login_view(request):
    message = ""
    username = ""
    if request.method == "POST":
        username = request.POST.get("username", "")
        result = login_with_policy(request, username, request.POST.get("password", ""))
        if result.ok:
            return redirect("home")
        message = result.message
    return render(
        request,
        "accounts/login.html",
        {"message": message, "username": username},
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
