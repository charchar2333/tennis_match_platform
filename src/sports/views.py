"""校园运动百科与社团门户视图。"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_safe

from audit.services import client_ip
from matches.catalog import catalog, visible_events
from org.models import Role
from org.permissions import require_manager
from sports.forms import SportProfileManageForm, SportProfileStaffForm
from sports.models import SportProfile
from sports.services import (
    SportError,
    can_edit_sport,
    create_sport_profile,
    require_sport_editor,
    update_sport_profile,
)


@require_safe
def sport_list(request):
    sports = list(SportProfile.objects.select_related("club_group").order_by("sort_order", "pk"))
    counts = {}
    if request.user.is_authenticated:
        counts = dict(
            visible_events(request.user)
            .values_list("sport")
            .annotate(total=Count("pk"))
        )
    for item in sports:
        item.event_count = counts.get(item.slug, 0)
        item.editable = can_edit_sport(request.user, item)
    return render(
        request,
        "sports/list.html",
        {
            "sports": sports,
            "can_create": request.user.is_authenticated and request.user.role == Role.MANAGER,
        },
    )


@require_safe
def sport_detail(request, slug):
    sport = get_object_or_404(SportProfile.objects.select_related("club_group"), slug=slug)
    can_edit = can_edit_sport(request.user, sport)
    tournaments = (
        list(catalog(request.user).filter(sport=sport.slug)[:6])
        if request.user.is_authenticated
        else []
    )
    other_sports = SportProfile.objects.exclude(pk=sport.pk).order_by("sort_order", "pk")
    return render(
        request,
        "sports/detail.html",
        {
            "sport": sport,
            "can_edit": can_edit,
            "tournaments": tournaments,
            "other_sports": other_sports,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def sport_create(request):
    require_manager(request.user)
    form = SportProfileManageForm(request.POST if request.method == "POST" else None, is_edit=False)
    if form.is_valid():
        try:
            sport = create_sport_profile(request.user, ip=client_ip(request), **form.cleaned_data)
        except SportError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, f"已新建运动专栏「{sport.name}」。")
            return redirect("sports-detail", slug=sport.slug)
    return render(
        request,
        "sports/form.html",
        {
            "form": form,
            "title": "新增运动专栏",
            "submit_label": "创建专栏",
            "sport": None,
            "is_manager": True,
        },
        status=400 if form.is_bound else 200,
    )


@login_required
@require_http_methods(["GET", "POST"])
def sport_edit(request, slug):
    sport = get_object_or_404(SportProfile.objects.select_related("club_group"), slug=slug)
    require_sport_editor(request.user, sport)
    is_manager = request.user.role == Role.MANAGER
    initial = {
        "name": sport.name,
        "english_name": sport.english_name,
        "icon_name": sport.icon_name,
        "difficulty": sport.difficulty,
        "tagline": sport.tagline,
        "campus_venues": sport.campus_venues,
        "overview": sport.overview,
        "rules_summary": sport.rules_summary,
        "equipment_guide": sport.equipment_guide,
        "club_intro": sport.club_intro,
    }
    if is_manager:
        initial["club_group"] = sport.club_group_id
        initial["sort_order"] = sport.sort_order
        form = SportProfileManageForm(
            request.POST if request.method == "POST" else None,
            initial=initial,
            is_edit=True,
        )
    else:
        form = SportProfileStaffForm(
            request.POST if request.method == "POST" else None,
            initial=initial,
        )

    if form.is_valid():
        try:
            sport = update_sport_profile(
                request.user,
                sport,
                ip=client_ip(request),
                **form.cleaned_data,
            )
        except SportError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, f"运动专栏「{sport.name}」已更新。")
            return redirect("sports-detail", slug=sport.slug)

    return render(
        request,
        "sports/form.html",
        {
            "form": form,
            "title": f"编辑「{sport.name}」专栏",
            "submit_label": "保存修改",
            "sport": sport,
            "is_manager": is_manager,
        },
        status=400 if form.is_bound else 200,
    )
