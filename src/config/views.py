"""演示首页。主责：周启泰。"""
from django.shortcuts import render

from matches.catalog import catalog
from matches.models import STAFF_ROLES


def home(request):
    if not request.user.is_authenticated:
        return render(request, "home.html")
    return render(request, "home.html", {
        "tournaments": catalog(request.user)[:3],
        "can_manage": request.user.role in STAFF_ROLES,
    })
