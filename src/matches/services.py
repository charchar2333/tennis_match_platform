"""赛事、报名、排赛、认领与赛果状态。主责：周启泰。"""
from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from audit.services import record
from leave.models import LeaveRequest, LeaveStatus
from matches.models import STAFF_ROLES, Fixture, Registration, Tournament
from org.models import Role, User
from org.permissions import require_role


class MatchError(Exception):
    pass


class RegistrationError(MatchError):
    pass


class DirectResultError(MatchError):
    def __init__(self):
        super().__init__("请求不得携带目标状态")


def reject_target_state(payload):
    if {"status", "published", "schedule_published", "result_published"}.intersection(payload):
        raise DirectResultError()


def _has_control_chars(text):
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _validate_tournament(name, event_type, signup_start, signup_end, format_note=""):
    if not name.strip() or len(name) > 80:
        raise MatchError("赛事名称须为 1 至 80 字")
    if event_type != Tournament.EventType.SINGLES:
        raise MatchError("目前只接受单打赛事")
    if signup_end <= signup_start:
        raise MatchError("报名截止时间必须晚于开始时间")
    clean_note = (format_note or "").strip()
    if len(clean_note) > 80 or _has_control_chars(clean_note):
        raise MatchError("赛制说明长度不能超过 80 字且不可包含控制字符")


@transaction.atomic
def create_tournament(
    staff, *, name, event_type, signup_start, signup_end,
    sport="tennis", host_club=None, format_note="", ip=None,
):
    from sports.models import SportProfile

    require_role(staff, *STAFF_ROLES)
    clean_sport = (sport or "tennis").strip().lower()
    clean_note = (format_note or "").strip()
    _validate_tournament(name, event_type, signup_start, signup_end, clean_note)
    profile = SportProfile.objects.filter(slug=clean_sport).select_related("club_group").first()
    if clean_sport != "tennis" and profile is None:
        raise MatchError("请选择有效的运动项目")
    resolved_club = host_club
    if resolved_club is None:
        if profile is not None and profile.club_group_id is not None:
            resolved_club = profile.club_group
        elif getattr(staff, "work_group_id", None) is not None:
            resolved_club = staff.work_group
    tournament = Tournament.objects.create(
        name=name.strip(),
        sport=clean_sport,
        host_club=resolved_club,
        format_note=clean_note,
        event_type=event_type,
        signup_start=signup_start,
        signup_end=signup_end,
    )
    record(
        actor=staff,
        action="tournament_create",
        ip=ip,
        after=f"tournament={tournament.pk} sport={tournament.sport} draft",
    )
    return tournament


@transaction.atomic
def publish_tournament(staff, tournament, ip=None):
    require_role(staff, *STAFF_ROLES)
    _validate_tournament(
        tournament.name, tournament.event_type, tournament.signup_start, tournament.signup_end
    )
    if not Tournament.objects.filter(pk=tournament.pk, published=False).update(published=True):
        raise MatchError("赛事已发布")
    record(
        actor=staff, action="tournament_publish", ip=ip,
        before="draft", after=f"tournament={tournament.pk} published",
    )


def register_player(player, tournament, ip=None):
    try:
        require_role(player, Role.PLAYER)
    except PermissionDenied as exc:
        raise RegistrationError("只有选手可以报名") from exc
    if not tournament.published or tournament.event_type != Tournament.EventType.SINGLES:
        raise RegistrationError("只能报名已发布的单打赛事")
    now = timezone.now()
    if not tournament.signup_start <= now <= tournament.signup_end:
        raise RegistrationError("不在报名时段")
    try:
        with transaction.atomic():
            registration = Registration.objects.create(tournament=tournament, player=player)
            record(
                actor=player, action="player_register", ip=ip,
                after=f"tournament={tournament.pk} registration={registration.pk}",
            )
    except IntegrityError as exc:
        if Registration.objects.filter(tournament=tournament, player=player).exists():
            raise RegistrationError("不能重复报名") from exc
        raise
    return registration


def _validate_schedule(tournament, player_a, player_b, referee, court, scheduled_at):
    if not tournament.published:
        raise MatchError("请先发布赛事")
    if player_a == player_b:
        raise MatchError("请选择两名不同的选手")
    registered = Registration.objects.filter(
        tournament=tournament, player_id__in=(player_a.pk, player_b.pk),
        player__role=Role.PLAYER, player__is_active=True,
    )
    if registered.count() != 2:
        raise MatchError("对阵双方须为本赛事已报名的选手")
    if referee and not User.objects.filter(pk=referee.pk, role=Role.REFEREE, is_active=True).exists():
        raise MatchError("请指定有效的裁判")
    if not court.strip() or len(court) > 40 or scheduled_at is None:
        raise MatchError("请填写场次时间和 1 至 40 字的场地")


def _check_conflicts(fixture, interval_minutes=0, unique_pair=False):
    # SQLite serializes writers. Check after the write, before committing, to
    # prevent two concurrent requests both observing an empty slot.
    when = fixture.scheduled_at
    if not when:
        return
    others = Fixture.objects.exclude(pk=fixture.pk)
    players = [fixture.player_a_id, fixture.player_b_id]
    if unique_pair and others.filter(tournament_id=fixture.tournament_id,
                                    player_a_id__in=players, player_b_id__in=players).exists():
        raise MatchError("该对阵已安排，请重新生成赛程")
    ids = players + ([fixture.referee_id] if fixture.referee_id else [])
    # Respect both schedules' configured spacing, even on a subsequent manual edit.
    spacing = max(interval_minutes, fixture.interval_minutes)
    window = timedelta(minutes=max(240, spacing))
    slots = others.filter(scheduled_at__gt=when-window, scheduled_at__lt=when+window)
    related = slots.filter(Q(player_a_id__in=ids) | Q(player_b_id__in=ids)
                           | Q(referee_id__in=ids) | Q(court__iexact=fixture.court))
    for pk, start, minutes in related.values_list("pk", "scheduled_at", "interval_minutes"):
        if start == when or abs(start-when) < timedelta(minutes=max(minutes, spacing)):
            raise MatchError(f"与第 {pk} 场的人员或场地冲突，请调整时间或场地")
    delta = timedelta(minutes=spacing) or timedelta(microseconds=1)
    if LeaveRequest.objects.filter(status=LeaveStatus.APPROVED, applicant_id__in=ids,
                                   original_start__gt=when-delta, original_start__lt=when+delta).exists():
        raise MatchError("选手或裁判在该时段已获准请假，请更换人员或调整时间")


def _schedule_state(fixture):
    return (
        f"fixture={fixture.pk} players={fixture.player_a_id},{fixture.player_b_id} "
        f"referee={fixture.referee_id} time={fixture.scheduled_at} court={fixture.court}"
    )


def _unchanged_schedule(fixture):
    # Compare the submitted snapshot so a concurrent claim or edit cannot be overwritten.
    return Fixture.objects.filter(
        pk=fixture.pk, tournament_id=fixture.tournament_id, player_a_id=fixture.player_a_id,
        player_b_id=fixture.player_b_id, referee_id=fixture.referee_id,
        court=fixture.court, scheduled_at=fixture.scheduled_at, interval_minutes=fixture.interval_minutes,
        schedule_published=fixture.schedule_published, result_published=fixture.result_published,
        winner_id=fixture.winner_id, score_summary=fixture.score_summary,
    )


def save_fixture(staff, tournament, *, player_a, player_b, referee, court,
                 scheduled_at, fixture=None, ip=None, interval_minutes=0, unique_pair=False):
    require_role(staff, *STAFF_ROLES)
    _validate_schedule(tournament, player_a, player_b, referee, court, scheduled_at)
    data = dict(player_a=player_a, player_b=player_b, referee=referee,
                court=court.strip(), scheduled_at=scheduled_at)
    with transaction.atomic():
        if fixture is None:
            fixture = Fixture.objects.create(tournament=tournament, interval_minutes=interval_minutes, **data)
            _check_conflicts(fixture, interval_minutes, unique_pair)
            record(actor=staff, action="fixture_create", ip=ip, after=_schedule_state(fixture))
            return fixture
        if fixture.tournament_id != tournament.pk or (fixture.result_published and fixture.schedule_published):
            raise MatchError("无法调整该场次")
        before = _schedule_state(fixture)
        current = _unchanged_schedule(fixture)
        if {player_a.pk, player_b.pk} != {fixture.player_a_id, fixture.player_b_id}:
            if fixture.result_published:
                raise MatchError("已有赛果的场次不能更换选手")
            data["winner"] = None
            data["score_summary"] = ""
        if not current.update(**data):
            raise MatchError("场次已更新，请刷新后重试")
        fixture.refresh_from_db()
        _check_conflicts(fixture, interval_minutes)
        record(actor=staff, action="fixture_adjust", ip=ip, before=before, after=_schedule_state(fixture))
        return fixture


def publish_schedule(staff, fixture, ip=None):
    require_role(staff, *STAFF_ROLES)
    _validate_schedule(
        fixture.tournament, fixture.player_a, fixture.player_b, fixture.referee,
        fixture.court, fixture.scheduled_at,
    )
    with transaction.atomic():
        if fixture.schedule_published or not _unchanged_schedule(fixture).update(schedule_published=True):
            raise MatchError("赛程已更新或已发布")
        _check_conflicts(fixture)
        record(
            actor=staff, action="schedule_publish", ip=ip,
            before="draft", after=f"fixture={fixture.pk} published",
        )


@transaction.atomic
def claim_fixture(referee, fixture, ip=None):
    require_role(referee, Role.REFEREE)
    claimed = Fixture.objects.filter(
        pk=fixture.pk, tournament__published=True, schedule_published=True,
        result_published=False, referee__isnull=True,
    ).update(referee=referee)
    if not claimed:
        raise MatchError("该场次目前不可认领")
    _check_conflicts(Fixture.objects.get(pk=fixture.pk))
    record(
        actor=referee, action="fixture_claim", ip=ip,
        before="unassigned", after=f"fixture={fixture.pk} referee={referee.pk}",
    )


def _check_result_fixture(fixture):
    if not fixture.tournament.published or not fixture.schedule_published:
        raise MatchError("请先发布赛程")
    if fixture.result_published:
        raise MatchError("赛果已发布")


def record_result(staff, fixture, winner, loser, payload, ip, score_summary=""):
    require_role(staff, *STAFF_ROLES)
    reject_target_state(payload)
    _check_result_fixture(fixture)
    if not winner or not loser or winner == loser or {winner.pk, loser.pk} != {
        fixture.player_a_id, fixture.player_b_id,
    }:
        raise MatchError("胜负双方须为该场两名不同的参赛选手")
    clean_score = (score_summary or "").strip()
    if len(clean_score) > 60 or _has_control_chars(clean_score):
        raise MatchError("比分详情不能超过 60 字且不可包含控制字符")
    with transaction.atomic():
        if not _unchanged_schedule(fixture).update(
            winner=winner, score_summary=clean_score,
        ):
            raise MatchError("场次或赛果已更新，请刷新后重试")
        after = f"fixture={fixture.pk} winner={winner.pk} loser={loser.pk}"
        if clean_score:
            after = f"{after} score={clean_score}"
        record(
            actor=staff, action="result_record", ip=ip,
            before="unpublished", after=after,
        )


def publish_result(staff, fixture, winner, payload, ip):
    require_role(staff, *STAFF_ROLES)
    reject_target_state(payload)
    _check_result_fixture(fixture)
    if fixture.loser is None or fixture.player_a_id == fixture.player_b_id:
        raise MatchError("请先登记有效的赛果")
    if winner is not None and winner.pk != fixture.winner_id:
        raise MatchError("发布时不能修改已登记的胜者")
    with transaction.atomic():
        if not _unchanged_schedule(fixture).update(result_published=True):
            raise MatchError("赛果已更新，请刷新后重试")
        record(actor=staff, action="result_publish", ip=ip, before="unpublished", after="published")
    fixture.result_published = True
    return fixture
