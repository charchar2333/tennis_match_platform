"""从当前用户可见的赛事生成首页和赛事列表。"""
from django.db.models import Case, Count, Exists, OuterRef, Q, Subquery, Value, When
from django.utils import timezone

from matches.leave_bridge import claimable_fixtures
from matches.models import STAFF_ROLES, Registration, Tournament
from org.models import Role


def visible_events(user):
    events = Tournament.objects.all()
    if user.role not in STAFF_ROLES:
        events = events.filter(published=True)
    return events


def catalog(user):
    now = timezone.now()
    published = Q(published=True, fixtures__schedule_published=True)
    events = visible_events(user).annotate(
        phase=Case(
            When(published=False, then=Value("draft")),
            When(signup_start__gt=now, then=Value("upcoming")),
            When(signup_end__lt=now, then=Value("closed")),
            default=Value("open"),
        ),
        schedule_count=Count("fixtures", filter=published),
    )
    if user.role == Role.PLAYER:
        mine = Registration.objects.filter(tournament_id=OuterRef("pk"), player=user)
        events = events.annotate(registered=Exists(mine))
    elif user.role == Role.REFEREE:
        claimable_ids = claimable_fixtures(now).values("pk")
        vacant = Q(published=True, fixtures__pk__in=Subquery(claimable_ids))
        events = events.annotate(vacancies=Count("fixtures", filter=vacant, distinct=True))
    return events.order_by("-pk")


def filtered_catalog(user, params):
    filters = {"": "全部", "open": "报名中", "upcoming": "未开始", "closed": "已截止"}
    if user.role in STAFF_ROLES:
        filters["draft"] = "草稿"
    elif user.role == Role.REFEREE:
        filters["vacant"] = "可认领"
    elif user.role == Role.PLAYER:
        filters["mine"] = "已报名"
    status = params.get("status", "")
    if status not in filters:
        status = ""
    search = params.get("q", "").strip()[:80]
    events = catalog(user)
    if search:
        events = events.filter(name__icontains=search)
    if status == "mine":
        events = events.filter(registered=True)
    elif status == "vacant":
        events = events.filter(vacancies__gt=0)
    elif status:
        events = events.filter(phase=status)
    return {"tournaments": events, "filters": filters, "status": status, "search": search}
