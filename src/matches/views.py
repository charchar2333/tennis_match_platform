"""赛事管理与已发布内容的浏览入口。"""
from hashlib import sha256

from django.contrib.auth.decorators import login_required
from django.db.models import Exists, OuterRef
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from audit.services import client_ip
from leave.models import LeaveRequest, LeaveStatus
from matches import services
from matches.forms import FixtureForm, ResultForm, TournamentForm
from matches.models import STAFF_ROLES, Fixture, Registration, Tournament
from matches.ranking import published_results, standings
from org.models import Role
from org.permissions import require_role


def _events(user):
    events = Tournament.objects.all()
    if user.role in STAFF_ROLES:
        return events
    return events.filter(published=True)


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


def _done(request, tournament, **data):
    if request.POST.get("return_to") == "event":
        return redirect("tournament-detail", pk=tournament.pk)
    return JsonResponse(data)


@login_required
@require_safe
def tournament_list(request):
    return render(request, "matches/list.html", {
        "tournaments": _events(request.user).order_by("-pk"),
        "can_manage": request.user.role in STAFF_ROLES,
    })


@login_required
@require_safe
def tournament_detail(request, pk):
    user = request.user
    tournament = get_object_or_404(_events(user), pk=pk)
    can_manage = user.role in STAFF_ROLES
    schedules = _schedules(tournament)
    schedule = schedules.filter(schedule_published=True) if tournament.published else schedules.none()
    results = list(published_results(tournament))
    managed_fixtures = ()
    if can_manage:
        approved_leave = LeaveRequest.objects.filter(fixture_id=OuterRef("pk"), status=LeaveStatus.APPROVED)
        managed_fixtures = schedules.annotate(approved_leave=Exists(approved_leave))
    return render(request, "matches/detail.html", {
        "tournament": tournament, "can_manage": can_manage,
        "schedule": schedule, "results": results, "ranking": list(standings(results)),
        "managed_fixtures": managed_fixtures,
        "registration_open": tournament.signup_start <= timezone.now() <= tournament.signup_end,
        "registered": user.role == Role.PLAYER and tournament.registrations.filter(player=user).exists(),
    })


@login_required
@require_http_methods(["GET", "POST"])
def tournament_create(request):
    require_role(request.user, *STAFF_ROLES)
    form = TournamentForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            services.reject_target_state(request.POST)
            tournament = services.create_tournament(request.user, ip=client_ip(request), **form.cleaned_data)
        except services.MatchError as exc:
            form.add_error(None, str(exc))
        else:
            return redirect("tournament-detail", pk=tournament.pk)
    return render(request, "matches/form.html", {"form": form, "title": "创建赛事"},
                  status=400 if form.is_bound else 200)


@login_required
@require_POST
def tournament_publish(request, pk):
    require_role(request.user, *STAFF_ROLES)
    tournament = get_object_or_404(Tournament, pk=pk)
    try:
        services.reject_target_state(request.POST)
        services.publish_tournament(request.user, tournament, client_ip(request))
    except services.MatchError as exc:
        return _error(request, tournament, exc)
    return _done(request, tournament, id=pk, published=True)


@login_required
@require_POST
def register(request, pk):
    require_role(request.user, Role.PLAYER)
    tournament = get_object_or_404(_events(request.user), pk=pk)
    try:
        registration = services.register_player(request.user, tournament, client_ip(request))
    except services.RegistrationError as exc:
        return _error(request, tournament, exc)
    return _done(request, tournament, id=registration.pk)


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
        "registrations": registrations.order_by("player__username"), "tournament": tournament,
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
    fixtures = Fixture.objects.filter(
        referee=request.user, tournament__published=True, schedule_published=True,
    ).select_related("tournament", "player_a", "player_b").order_by("scheduled_at", "pk")
    return render(request, "matches/assignments.html", {"fixtures": fixtures})


def _fixture_revision(fixture):
    snapshot = (
        fixture.pk, fixture.player_a_id, fixture.player_b_id, fixture.referee_id,
        fixture.scheduled_at, fixture.court, fixture.schedule_published,
        fixture.winner_id, fixture.result_published,
    )
    return sha256(repr(snapshot).encode()).hexdigest()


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
            "player_a": fixture.player_a_id, "player_b": fixture.player_b_id,
            "referee": fixture.referee_id, "scheduled_at": fixture.scheduled_at,
            "court": fixture.court, "revision": _fixture_revision(fixture),
        }
    form = FixtureForm(tournament, request.POST if request.method == "POST" else None, initial=initial)
    if form.is_valid():
        try:
            services.reject_target_state(request.POST)
            if form.cleaned_data.pop("revision") != initial.get("revision", ""):
                raise services.MatchError("场次已更新，请返回赛事页面后重新打开调整表单")
            services.save_fixture(
                request.user, tournament, fixture=fixture, ip=client_ip(request), **form.cleaned_data,
            )
        except services.MatchError as exc:
            form.add_error(None, str(exc))
        else:
            return redirect("tournament-detail", pk=pk)
    return render(request, "matches/form.html", {
        "form": form, "title": "调整场次" if fixture else "安排场次", "tournament": tournament,
    }, status=400 if form.is_bound else 200)


@login_required
@require_POST
def schedule_publish(request, pk):
    require_role(request.user, *STAFF_ROLES)
    fixture = get_object_or_404(Fixture.objects.select_related("tournament"), pk=pk)
    try:
        services.reject_target_state(request.POST)
        services.publish_schedule(request.user, fixture, client_ip(request))
    except services.MatchError as exc:
        return _error(request, fixture.tournament, exc)
    return _done(request, fixture.tournament, id=pk, schedule_published=True)


@login_required
@require_POST
def fixture_claim(request, pk):
    require_role(request.user, Role.REFEREE)
    fixture = get_object_or_404(Fixture.objects.select_related("tournament"), pk=pk,
                                tournament__published=True, schedule_published=True)
    try:
        services.claim_fixture(request.user, fixture, client_ip(request))
    except services.MatchError as exc:
        return _error(request, fixture.tournament, exc, status=409)
    return _done(request, fixture.tournament, id=pk, referee_id=request.user.pk)


@login_required
@require_http_methods(["GET", "POST"])
def result_record(request, pk):
    require_role(request.user, *STAFF_ROLES)
    fixture = get_object_or_404(Fixture.objects.select_related("tournament"), pk=pk)
    form = ResultForm(
        fixture, request.POST if request.method == "POST" else None,
        initial={"winner_id": fixture.winner, "loser_id": fixture.loser},
    )
    if form.is_valid():
        try:
            services.record_result(request.user, fixture, form.cleaned_data["winner_id"],
                                   form.cleaned_data["loser_id"], request.POST, client_ip(request))
        except services.MatchError as exc:
            form.add_error(None, str(exc))
        else:
            return redirect("tournament-detail", pk=fixture.tournament_id)
    return render(request, "matches/form.html", {
        "form": form, "title": "登记赛果", "tournament": fixture.tournament,
    }, status=400 if form.is_bound else 200)


@login_required
@require_POST
def publish_view(request, pk):
    require_role(request.user, *STAFF_ROLES)
    fixture = get_object_or_404(Fixture.objects.select_related("tournament"), pk=pk)
    try:
        if "winner_id" in request.POST and request.POST["winner_id"] != str(fixture.winner_id):
            raise services.MatchError("发布时不能修改已登记的胜者")
        services.publish_result(request.user, fixture, None, request.POST, client_ip(request))
    except services.MatchError as exc:
        return _error(request, fixture.tournament, exc)
    return _done(request, fixture.tournament, id=pk, result_published=True)
