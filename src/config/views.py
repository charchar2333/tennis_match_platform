"""演示首页。主责：周启泰。"""
from django.shortcuts import render

from matches.catalog import catalog
from matches.models import STAFF_ROLES
from notice.models import Announcement, AnnouncementStatus
from sports.models import SportProfile


def home(request):
    sports = list(SportProfile.objects.select_related("club_group").order_by("sort_order", "pk"))
    if not request.user.is_authenticated:
        return render(request, "home.html", {"sports": sports})
    announcements = (
        Announcement.objects.filter(status=AnnouncementStatus.PUBLISHED)
        .select_related("author")
        .order_by("-updated_at", "-pk")[:3]
    )
    return render(request, "home.html", {
        "sports": sports,
        "tournaments": catalog(request.user)[:3],
        "announcements": announcements,
        "can_manage": request.user.role in STAFF_ROLES,
    })
