"""校网球社首页：直接展示网球赛历、社团指南、公告与本人入口。主责：周启泰。"""
from django.shortcuts import render
from django.utils import timezone

from guide.models import GuideEntry
from matches.catalog import catalog
from matches.models import STAFF_ROLES, Fixture
from notice.models import Announcement, AnnouncementStatus


def home(request):
    if not request.user.is_authenticated:
        return render(request, "home.html")
    upcoming_fixtures = list(
        Fixture.objects.filter(
            tournament__published=True,
            schedule_published=True,
            result_published=False,
            scheduled_at__gte=timezone.now(),
        )
        .select_related("tournament", "player_a", "player_b", "referee")
        .order_by("scheduled_at", "pk")[:5]
    )
    notices = list(
        Announcement.objects.filter(status=AnnouncementStatus.PUBLISHED)
        .select_related("author", "tournament")
        .order_by("-published_at", "-updated_at", "-pk")[:3]
    )
    guides = list(
        GuideEntry.objects.filter(is_verified=True)
        .order_by("category", "-verified_date", "-pk")[:4]
    )
    return render(
        request,
        "home.html",
        {
            "tournaments": catalog(request.user)[:3],
            "upcoming_fixtures": upcoming_fixtures,
            "notices": notices,
            "guides": guides,
            "can_manage": request.user.role in STAFF_ROLES,
        },
    )
