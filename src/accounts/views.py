"""登录与退出页面。主责：李哲。"""
from django.contrib.auth import logout as end_session
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from accounts.services import login_with_policy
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
