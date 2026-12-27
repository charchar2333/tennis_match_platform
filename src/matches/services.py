"""赛事、报名、排赛、认领与赛果状态。主责：周启泰。"""
import json
from hashlib import sha256
from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from audit.services import record
from matches.leave_bridge import has_approved_leave_conflict
from matches.models import STAFF_ROLES, Fixture, Registration, Tournament, claimable_fixture_q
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


def _validate_interval(interval_minutes):
    if interval_minutes is None or interval_minutes == "":
        return 0
    try:
        minutes = int(interval_minutes)
    except (TypeError, ValueError) as exc:
        raise MatchError("场次间隔须为 0 或 15 至 240 的整数分钟") from exc
    if minutes != 0 and (minutes < 15 or minutes > 240):
        raise MatchError("场次间隔须为 0（不设额外缓冲）或 15 至 240 分钟")
    return minutes


def _validate_tournament(name, event_type, signup_start, signup_end, format_note=""):
    if not name.strip() or len(name.strip()) > 80 or _has_control_chars(name.strip()):
        raise MatchError("赛事名称须为 1 至 80 字且不含控制字符")
    if event_type != Tournament.EventType.SINGLES:
        raise MatchError("网球社平台只接受网球单打赛事")
    if signup_end <= signup_start:
        raise MatchError("报名截止时间必须晚于开始时间")
    clean_note = (format_note or "").strip()
    if len(clean_note) > 80 or _has_control_chars(clean_note):
        raise MatchError("赛制说明长度不能超过 80 字且不可包含控制字符")


def _lock_tournament(tournament_id):
    # 先执行无值变化的 UPDATE，在 SQLite 事务首条语句获取 RESERVED 写锁，避免并发 DEFERRED 升级死锁；
    # 在支持行锁的数据库上同时锁定目标赛事行。
    if not Tournament.objects.filter(pk=tournament_id).update(published=F("published")):
        raise MatchError("赛事不存在，请刷新后重试")
    return Tournament.objects.select_for_update().get(pk=tournament_id)


@transaction.atomic
def create_tournament(
    staff, *, name, signup_start, signup_end, event_type=Tournament.EventType.SINGLES,
    format_note="", ip=None,
):
    require_role(staff, *STAFF_ROLES)
    clean_type = event_type or Tournament.EventType.SINGLES
    clean_note = (format_note or "").strip()
    signup_start = signup_start.replace(microsecond=0)
    signup_end = signup_end.replace(microsecond=0)
    _validate_tournament(name, clean_type, signup_start, signup_end, clean_note)
    tournament = Tournament.objects.create(
        name=name.strip(),
        event_type=clean_type,
        format_note=clean_note,
        signup_start=signup_start,
        signup_end=signup_end,
    )
    record(actor=staff, action="tournament_create", ip=ip, after=f"tournament={tournament.pk} draft")
    return tournament


def _event_state(event):
    return json.dumps({
        "赛事编号": event.pk, "名称": event.name, "项目": event.event_type,
        "赛制说明": event.format_note, "已发布": event.published,
        "报名开始": timezone.localtime(event.signup_start).isoformat(),
        "报名截止": timezone.localtime(event.signup_end).isoformat(),
    }, ensure_ascii=False)


def tournament_revision(event):
    return sha256(_event_state(event).encode()).hexdigest()


@transaction.atomic
def update_tournament(staff, tournament, *, revision, name, event_type, format_note,
                      signup_start, signup_end, ip=None):
    require_role(staff, *STAFF_ROLES)
    clean_note = (format_note or "").strip()
    signup_start = signup_start.replace(microsecond=0)
    signup_end = signup_end.replace(microsecond=0)
    _validate_tournament(name, event_type, signup_start, signup_end, clean_note)
    current = _lock_tournament(tournament.pk)
    stale = "赛事信息已变更，请返回详情页重新编辑。"
    if tournament_revision(current) != revision:
        raise MatchError(stale)
    if event_type != current.event_type:
        raise MatchError("不能变更比赛项目")
    cur_start = current.signup_start.replace(microsecond=0)
    cur_end = current.signup_end.replace(microsecond=0)
    if current.registrations.exists():
        if signup_start > cur_start:
            raise MatchError("已有选手报名，不能推迟报名开始时间。")
        if signup_end < cur_end and signup_end < timezone.now():
            raise MatchError("已有选手报名，不能将截止时间提前到过去。")
    before = _event_state(current)
    changes = dict(name=name.strip(), format_note=clean_note,
                   signup_start=signup_start, signup_end=signup_end)
    old = {field: getattr(current, field) for field in changes}
    old_normalized = {**old, "signup_start": cur_start, "signup_end": cur_end}
    if old_normalized == changes:
        return current
    if not Tournament.objects.filter(pk=current.pk, published=current.published,
                                     event_type=current.event_type, **old).update(**changes):
        raise MatchError(stale)
    current.refresh_from_db()
    record(actor=staff, action="tournament_edit", ip=ip,
           target=f"赛事 #{current.pk}", before=before, after=_event_state(current))
    return current


@transaction.atomic
def publish_tournament(staff, tournament, ip=None, *, expected_revision=None):
    require_role(staff, *STAFF_ROLES)
    target_revision = tournament_revision(tournament) if expected_revision is None else expected_revision
    current = _lock_tournament(tournament.pk)
    if current.published:
        raise MatchError("赛事已发布")
    if tournament_revision(current) != target_revision:
        raise MatchError("赛事信息已变更，请刷新页面核对后再发布。")
    _validate_tournament(
        current.name, current.event_type, current.signup_start,
        current.signup_end, current.format_note,
    )
    if not Tournament.objects.filter(pk=current.pk, published=False).update(published=True):
        raise MatchError("赛事已发布")
    record(
        actor=staff, action="tournament_publish", ip=ip,
        target=f"赛事 #{current.pk}",
        before="draft", after=f"tournament={current.pk} published",
    )


@transaction.atomic
def register_player(player, tournament, ip=None):
    try:
        require_role(player, Role.PLAYER)
    except PermissionDenied as exc:
        raise RegistrationError("只有选手可以报名") from exc
    try:
        tournament = _lock_tournament(tournament.pk)
    except MatchError as exc:
        raise RegistrationError("赛事不存在") from exc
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
    clean_court = (court or "").strip()
    if not clean_court or len(clean_court) > 40 or _has_control_chars(clean_court) or scheduled_at is None:
        raise MatchError("请填写场次时间和 1 至 40 字的场地")


def _check_conflicts(fixture, interval_minutes=0, unique_pair=False, *, pre_edit_start=None):
    """跨赛事统一复核场地、时段、间隔、人员及已获批缺席（SEC-REQ-12、R02、R03）。"""
    when = fixture.scheduled_at
    if not when:
        return
    others = Fixture.objects.exclude(pk=fixture.pk)
    players = [fixture.player_a_id, fixture.player_b_id]
    if unique_pair and others.filter(
        tournament_id=fixture.tournament_id,
        player_a_id__in=players,
        player_b_id__in=players,
    ).exists():
        raise MatchError("该对阵已安排，请重新核对或重新生成赛程")
    participant_ids = players + ([fixture.referee_id] if fixture.referee_id else [])
    spacing = max(int(interval_minutes or 0), int(fixture.interval_minutes or 0))
    window = timedelta(minutes=max(240, spacing))
    slots = others.filter(scheduled_at__gt=when - window, scheduled_at__lt=when + window)
    related = slots.filter(
        Q(player_a_id__in=participant_ids)
        | Q(player_b_id__in=participant_ids)
        | Q(referee_id__in=participant_ids)
        | Q(court__iexact=fixture.court)
    )
    for pk, start, minutes in related.values_list("pk", "scheduled_at", "interval_minutes"):
        if start == when or abs(start - when) < timedelta(minutes=max(minutes or 0, spacing)):
            raise MatchError(f"与第 {pk} 场的人员或场地冲突，请调整时间、场地或场次间隔")
    if has_approved_leave_conflict(
        participant_ids,
        when,
        spacing,
        editing_fixture_id=fixture.pk if pre_edit_start is not None else None,
        pre_edit_start=pre_edit_start,
    ):
        raise MatchError("所选时段存在已获准请假的人员，请一并调整缺席人员或改期")


def _schedule_state(fixture):
    return (
        f"fixture={fixture.pk} players={fixture.player_a_id},{fixture.player_b_id} "
        f"referee={fixture.referee_id} time={fixture.scheduled_at} "
        f"court={fixture.court} interval={fixture.interval_minutes}m"
    )


def _unchanged_schedule(fixture):
    return Fixture.objects.filter(
        pk=fixture.pk,
        tournament_id=fixture.tournament_id,
        player_a_id=fixture.player_a_id,
        player_b_id=fixture.player_b_id,
        referee_id=fixture.referee_id,
        court=fixture.court,
        scheduled_at=fixture.scheduled_at,
        interval_minutes=fixture.interval_minutes,
        schedule_published=fixture.schedule_published,
        result_published=fixture.result_published,
        winner_id=fixture.winner_id,
        score_summary=fixture.score_summary,
    )


def save_fixture(
    staff, tournament, *, player_a, player_b, referee, court,
    scheduled_at, fixture=None, ip=None, interval_minutes=None, unique_pair=False,
):
    require_role(staff, *STAFF_ROLES)
    _validate_schedule(tournament, player_a, player_b, referee, court, scheduled_at)
    if interval_minutes is None:
        resolved_interval = fixture.interval_minutes if fixture is not None else 0
    else:
        resolved_interval = _validate_interval(interval_minutes)
    data = dict(
        player_a=player_a,
        player_b=player_b,
        referee=referee,
        court=court.strip(),
        scheduled_at=scheduled_at,
        interval_minutes=resolved_interval,
    )
    with transaction.atomic():
        if fixture is None:
            fixture = Fixture.objects.create(tournament=tournament, **data)
            _check_conflicts(fixture, resolved_interval, unique_pair)
            record(actor=staff, action="fixture_create", ip=ip, after=_schedule_state(fixture))
            return fixture
        if fixture.tournament_id != tournament.pk or (fixture.result_published and fixture.schedule_published):
            raise MatchError("无法调整该场次")
        before = _schedule_state(fixture)
        old_interval = fixture.interval_minutes
        old_start = fixture.scheduled_at
        current = _unchanged_schedule(fixture)
        if {player_a.pk, player_b.pk} != {fixture.player_a_id, fixture.player_b_id}:
            if fixture.result_published:
                raise MatchError("已有赛果的场次不能更换选手")
            data["winner"] = None
            data["score_summary"] = ""
        if not current.update(**data):
            raise MatchError("场次已更新，请刷新后重试")
        updated = Fixture.objects.get(pk=fixture.pk)
        # 编辑时若未显式缩短，或与相邻场次比较时遵守双方所设较大间隔
        _check_conflicts(
            updated,
            max(resolved_interval, old_interval if interval_minutes is None else resolved_interval),
            pre_edit_start=old_start,
        )
        record(actor=staff, action="fixture_adjust", ip=ip, before=before, after=_schedule_state(updated))
    fixture.refresh_from_db()
    return fixture


def publish_schedule(staff, fixture, ip=None, *, expected_revision=None):
    require_role(staff, *STAFF_ROLES)
    target_revision = fixture.revision if expected_revision is None else expected_revision
    fixture.refresh_from_db()
    if target_revision != fixture.revision:
        raise MatchError("场次信息已更新，请刷新页面核对最新安排后再发布")
    if fixture.schedule_published:
        raise MatchError("赛程已更新或已发布")
    _validate_schedule(
        fixture.tournament, fixture.player_a, fixture.player_b, fixture.referee,
        fixture.court, fixture.scheduled_at,
    )
    with transaction.atomic():
        if not _unchanged_schedule(fixture).filter(schedule_published=False).update(schedule_published=True):
            raise MatchError("赛程已更新或已发布")
        updated = Fixture.objects.get(pk=fixture.pk)
        _check_conflicts(updated)
        record(
            actor=staff, action="schedule_publish", target=f"场次 #{fixture.pk}", ip=ip,
            before="draft", after=f"fixture={fixture.pk} published",
        )
    fixture.refresh_from_db()


def claim_fixture(referee, fixture, ip=None, *, expected_revision=None):
    require_role(referee, Role.REFEREE)
    target_revision = fixture.revision if expected_revision is None else expected_revision
    fixture.refresh_from_db()
    now = timezone.now()
    if target_revision != fixture.revision:
        if fixture.referee_id is not None:
            raise MatchError("该场次已被认领，请刷新页面")
        raise MatchError("场次安排已更新，请刷新页面核对最新时间与场地后再认领")
    if fixture.scheduled_at is None:
        raise MatchError("该场次尚未设定开赛时间，暂不可认领")
    if fixture.scheduled_at < now:
        raise MatchError("该场次已开赛，不能再认领执裁")
    if not fixture.is_claimable(now):
        raise MatchError("该场次目前不可认领")
    with transaction.atomic():
        claimed = _unchanged_schedule(fixture).filter(
            claimable_fixture_q(now),
        ).update(referee=referee)
        if not claimed:
            raise MatchError("该场次已更新或已被认领，请刷新后重试")
        updated = Fixture.objects.get(pk=fixture.pk)
        _check_conflicts(updated)
        record(
            actor=referee, action="fixture_claim", target=f"场次 #{fixture.pk}", ip=ip,
            before="unassigned", after=f"fixture={fixture.pk} referee={referee.pk}",
        )


def _check_result_fixture(fixture, now=None):
    if not fixture.tournament.published or not fixture.schedule_published:
        raise MatchError("请先发布赛程")
    if fixture.result_published:
        raise MatchError("赛果已发布")
    if fixture.scheduled_at is None:
        raise MatchError("请先设定有效的开赛时间，待比赛开始并确认完赛后再登记或发布赛果")
    current = now if now is not None else timezone.now()
    if fixture.scheduled_at > current:
        raise MatchError("该场次尚未到达开赛时间，请待比赛开始并确认完赛后再登记或发布赛果")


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
        raise MatchError("比分不能超过 60 字且不可包含控制字符")
    with transaction.atomic():
        if not _unchanged_schedule(fixture).update(winner=winner, score_summary=clean_score):
            raise MatchError("场次或赛果已更新，请刷新后重试")
        after = f"fixture={fixture.pk} winner={winner.pk} loser={loser.pk}"
        if clean_score:
            after = f"{after} score={clean_score}"
        record(
            actor=staff,
            action="result_record",
            target=f"场次 #{fixture.pk}",
            ip=ip,
            before="unpublished",
            after=after,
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
        after = f"published fixture={fixture.pk} winner={fixture.winner_id}"
        if fixture.score_summary:
            after = f"{after} score={fixture.score_summary}"
        record(
            actor=staff,
            action="result_publish",
            target=f"场次 #{fixture.pk}",
            ip=ip,
            before="unpublished",
            after=after,
        )
    fixture.result_published = True
    return fixture
