"""演示首页。主责：周启泰。"""
from django.shortcuts import render

from matches.catalog import catalog
from matches.models import STAFF_ROLES
from notice.models import Announcement, AnnouncementStatus


def home(request):
    if not request.user.is_authenticated:
        return render(request, "home.html")
    announcements = (
        Announcement.objects.filter(status=AnnouncementStatus.PUBLISHED)
        .select_related("author")
        .order_by("-updated_at", "-pk")[:3]
    )
    return render(request, "home.html", {
        "tournaments": catalog(request.user)[:3],
        "announcements": announcements,
        "can_manage": request.user.role in STAFF_ROLES,
    })
