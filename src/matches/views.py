"""赛事管理与已发布内容的浏览入口。主责：周启泰。"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Exists
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from audit.services import client_ip
from matches import services
from matches.catalog import catalog, filtered_catalog, visible_events
from matches.forms import FixtureForm, ResultForm, TournamentEditForm, TournamentForm
from matches.leave_bridge import active_leave_subquery
from matches.models import STAFF_ROLES, Fixture, Registration, Tournament
from matches.ranking import published_results, standings
from notice.models import Announcement, AnnouncementStatus
from org.models import Role
from org.permissions import require_role


def _schedules(tournament):
    return Fixture.objects.filter(tournament=tournament).select_related(
        "player_a", "player_b", "referee", "winner",
    ).order_by("scheduled_at", "pk")


def _error(request, tournament, exc, status=400):
    if request.POST.get("return_to") == "event":
        return render(
            request, "matches/error.html", {"tournament": tournament, "message": str(exc)},
            status=status,
        )
    return JsonResponse({"error": str(exc)}, status=status)


def _done(request, tournament, message, **data):
    if request.POST.get("return_to") == "event":
        messages.success(request, message)
        return redirect("tournament-detail", pk=tournament.pk)
    return JsonResponse(data)


@login_required
@require_safe
def tournament_list(request):
    return render(request, "matches/list.html", {
        **filtered_catalog(request.user, request.GET),
        "can_manage": request.user.role in STAFF_ROLES,
    })


@login_required
@require_safe
def tournament_detail(request, pk):
    user = request.user
    now = timezone.now()
    tournament = get_object_or_404(catalog(user), pk=pk)
    can_manage = user.role in STAFF_ROLES
    schedules = _schedules(tournament)
    schedule = (
        list(
            schedules.filter(schedule_published=True).annotate(
                approved_leave=Exists(active_leave_subquery())
            )
        )
        if tournament.published
        else []
    )
    for item in schedule:
        item.can_claim = item.is_claimable(now) and not item.approved_leave
    results = list(published_results(tournament))
    managed_fixtures = ()
    if can_manage:
        managed_fixtures = list(schedules.annotate(approved_leave=Exists(active_leave_subquery())))
        for item in managed_fixtures:
            item.can_record_result_now = item.can_record_result(now)
    notices = ()
    if tournament.published:
        notices = list(
            Announcement.objects.filter(
                tournament=tournament,
                status=AnnouncementStatus.PUBLISHED,
            )
            .select_related("author")
            .order_by("-updated_at", "-pk")[:5]
        )
    return render(request, "matches/detail.html", {
        "tournament": tournament,
        "tournament_revision": services.tournament_revision(tournament) if can_manage else "",
        "can_manage": can_manage,
        "schedule": schedule,
        "results": results,
        "ranking": list(standings(results)),
        "managed_fixtures": managed_fixtures,
        "notices": notices,
        "registration_count": tournament.registrations.count() if can_manage else None,
    })


@login_required
@require_http_methods(["GET", "POST"])
def tournament_create(request):
    require_role(request.user, *STAFF_ROLES)
    form = TournamentForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            services.reject_target_state(request.POST)
            tournament = services.create_tournament(
                request.user, ip=client_ip(request), **form.cleaned_data
            )
        except services.MatchError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "赛事草稿已保存，核对报名时间后即可发布。")
            return redirect("tournament-detail", pk=tournament.pk)
    return render(
        request,
        "matches/form.html",
        {"form": form, "title": "创建赛事"},
        status=400 if form.is_bound else 200,
    )


@login_required
@require_http_methods(["GET", "POST"])
def tournament_edit(request, pk):
    require_role(request.user, *STAFF_ROLES)
    tournament = get_object_or_404(Tournament, pk=pk)
    initial = {field: getattr(tournament, field) for field in TournamentForm.base_fields}
    initial["revision"] = services.tournament_revision(tournament)
    form = TournamentEditForm(request.POST if request.method == "POST" else None, initial=initial)
    if form.is_valid():
        try:
            services.reject_target_state(request.POST)
            services.update_tournament(request.user, tournament, ip=client_ip(request), **form.cleaned_data)
        except services.MatchError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "赛事信息已保存。")
            return redirect("tournament-detail", pk=pk)
    return render(request, "matches/form.html", {
        "form": form, "title": "编辑赛事", "tournament": tournament,
        "editing_event": True, "registration_count": tournament.registrations.count(),
    }, status=400 if form.is_bound else 200)


@login_required
@require_POST
def tournament_publish(request, pk):
    require_role(request.user, *STAFF_ROLES)
    tournament = get_object_or_404(Tournament, pk=pk)
    try:
        services.reject_target_state(request.POST)
        services.publish_tournament(
            request.user, tournament, client_ip(request),
            expected_revision=request.POST.get("revision", ""),
        )
    except services.MatchError as exc:
        return _error(request, tournament, exc)
    return _done(request, tournament, "赛事已发布，选手可在报名时段内报名。", id=pk, published=True)


@login_required
@require_POST
def register(request, pk):
    require_role(request.user, Role.PLAYER)
    tournament = get_object_or_404(visible_events(request.user), pk=pk)
    try:
        registration = services.register_player(request.user, tournament, client_ip(request))
    except services.RegistrationError as exc:
        return _error(request, tournament, exc)
    return _done(request, tournament, "报名已确认，可在「我的报名」查看。", id=registration.pk)


@login_required
@require_safe
def my_registrations(request):
    require_role(request.user, Role.PLAYER)
    registrations = Registration.objects.visible_to(request.user).select_related("tournament").order_by("-pk")
    return render(request, "matches/registrations.html", {"registrations": registrations})


@login_required
@require_safe
def tournament_registrations(request, pk):
    if request.user.role == Role.PLAYER:
        raise Http404
    require_role(request.user, *STAFF_ROLES)
    tournament = get_object_or_404(Tournament, pk=pk)
    registrations = tournament.registrations.visible_to(request.user).select_related("player", "tournament")
    return render(request, "matches/registrations.html", {
        "registrations": registrations.order_by("player__username"),
        "tournament": tournament,
    })


@login_required
@require_safe
def registration_detail(request, pk):
    registration = get_object_or_404(Registration.objects.visible_to(request.user), pk=pk)
    return JsonResponse({"id": registration.pk, "tournament_id": registration.tournament_id})


@login_required
@require_safe
def my_fixtures(request):
    require_role(request.user, Role.REFEREE)
    fixtures = (
        Fixture.objects.filter(
            referee=request.user,
            tournament__published=True,
            schedule_published=True,
        )
        .annotate(approved_leave=Exists(active_leave_subquery()))
        .select_related("tournament", "player_a", "player_b")
        .order_by("result_published", "scheduled_at", "pk")
    )
    return render(request, "matches/assignments.html", {"fixtures": fixtures})


@login_required
@require_http_methods(["GET", "POST"])
def fixture_form(request, pk, fixture_pk=None):
    require_role(request.user, *STAFF_ROLES)
    tournament = get_object_or_404(Tournament, pk=pk, published=True)
    fixture = None
    initial = {}
    if fixture_pk is not None:
        fixture = get_object_or_404(_schedules(tournament), pk=fixture_pk)
        initial = {
            "player_a": fixture.player_a_id,
            "player_b": fixture.player_b_id,
            "referee": fixture.referee_id,
            "scheduled_at": fixture.scheduled_at,
            "court": fixture.court,
            "interval_minutes": fixture.interval_minutes,
            "revision": fixture.revision,
        }
    form = FixtureForm(tournament, request.POST if request.method == "POST" else None, initial=initial)
    if form.is_valid():
        try:
            services.reject_target_state(request.POST)
            if form.cleaned_data.pop("revision") != initial.get("revision", ""):
                raise services.MatchError("场次已更新，请返回赛事页面后重新打开调整表单")
            saved = services.save_fixture(
                request.user,
                tournament,
                fixture=fixture,
                ip=client_ip(request),
                **form.cleaned_data,
            )
        except services.MatchError as exc:
            form.add_error(None, str(exc))
        else:
            state = "已更新，调整已生效。" if saved.schedule_published else "已保存，发布后其他人才能看到。"
            messages.success(request, f"第 {saved.pk} 场{state}")
            return redirect("tournament-detail", pk=pk)
    return render(request, "matches/form.html", {
        "form": form,
        "title": "调整场次" if fixture else "安排场次",
        "tournament": tournament,
        "fixture": fixture,
        "short_roster": form.fields["player_a"].queryset.count() < 2,
    }, status=400 if form.is_bound else 200)


@login_required
@require_POST
def schedule_publish(request, pk):
    require_role(request.user, *STAFF_ROLES)
    fixture = get_object_or_404(Fixture.objects.select_related("tournament"), pk=pk)
    try:
        services.reject_target_state(request.POST)
        expected_revision = request.POST.get("revision", "")
        services.publish_schedule(
            request.user,
            fixture,
            client_ip(request),
            expected_revision=expected_revision,
        )
    except services.MatchError as exc:
        return _error(request, fixture.tournament, exc)
    return _done(request, fixture.tournament, f"第 {pk} 场赛程已发布。", id=pk, schedule_published=True)


@login_required
@require_POST
def fixture_claim(request, pk):
    require_role(request.user, Role.REFEREE)
    fixture = get_object_or_404(
        Fixture.objects.select_related("tournament"),
        pk=pk,
        tournament__published=True,
        schedule_published=True,
    )
    try:
        expected_revision = request.POST.get("revision", "")
        services.claim_fixture(
            request.user,
            fixture,
            client_ip(request),
            expected_revision=expected_revision,
        )
    except services.MatchError as exc:
        return _error(request, fixture.tournament, exc, status=409)
    return _done(
        request,
        fixture.tournament,
        f"已认领第 {pk} 场，可在「我的执裁」查看。",
        id=pk,
        referee_id=request.user.pk,
    )


@login_required
@require_http_methods(["GET", "POST"])
def result_record(request, pk):
    require_role(request.user, *STAFF_ROLES)
    fixture = get_object_or_404(
        Fixture.objects.select_related("tournament", "player_a", "player_b", "winner"),
        pk=pk,
    )
    result_blocked_reason = ""
    try:
        services._check_result_fixture(fixture)
    except services.MatchError as exc:
        result_blocked_reason = str(exc)
    form = ResultForm(
        fixture,
        request.POST if request.method == "POST" else None,
        initial={
            "revision": fixture.revision,
            "winner_id": fixture.winner,
            "loser_id": fixture.loser,
            "score_summary": fixture.score_summary,
        },
    )
    if form.is_valid():
        try:
            submitted_rev = form.cleaned_data.get("revision") or ""
            if submitted_rev and submitted_rev != fixture.revision:
                raise services.MatchError("场次或赛果已更新，请刷新后重新核对")
            services.record_result(
                request.user,
                fixture,
                form.cleaned_data["winner_id"],
                form.cleaned_data["loser_id"],
                request.POST,
                client_ip(request),
                score_summary=form.cleaned_data.get("score_summary", ""),
            )
        except services.MatchError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, f"第 {pk} 场赛果已登记，复核后发布才会计入积分。")
            return redirect("tournament-detail", pk=fixture.tournament_id)
    return render(request, "matches/form.html", {
        "form": form,
        "title": "登记赛果",
        "tournament": fixture.tournament,
        "fixture": fixture,
        "result_blocked_reason": result_blocked_reason,
    }, status=400 if form.is_bound else 200)


@login_required
@require_POST
def publish_view(request, pk):
    require_role(request.user, *STAFF_ROLES)
    fixture = get_object_or_404(Fixture.objects.select_related("tournament"), pk=pk)
    try:
        if "winner_id" in request.POST and request.POST["winner_id"] != str(fixture.winner_id):
            raise services.MatchError("发布时不能修改已登记的胜者")
        if request.POST.get("result_revision") != fixture.revision:
            raise services.MatchError("赛果或比分已变化，请重新核对胜方、比分与对阵后再发布")
        services.publish_result(request.user, fixture, None, request.POST, client_ip(request))
    except services.MatchError as exc:
        return _error(request, fixture.tournament, exc)
    return _done(
        request,
        fixture.tournament,
        f"第 {pk} 场赛果已发布，积分排名已更新。",
        id=pk,
        result_published=True,
    )
