"""AI 智能排赛、请假调赛与校园运动助手工作流引擎。对应 TM-14 ~ TM-18。"""
from collections import defaultdict
from datetime import datetime, timedelta
from itertools import combinations
import json
import re

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from assistant.guardrails import (
    PromptInjectionBlocked,
    RateLimitExceeded,
    check_rate_limit,
    detect_prompt_injection,
    sanitize_output,
    validate_question,
)
from assistant.llm import (
    LLMGatewayError,
    call_chat_completion,
    extract_json_object,
    is_live_llm_configured,
)
from assistant.models import AIAssistantLog, AIWorkflowDraft
from assistant.tools import (
    detect_sport_slug,
    tool_leave_reason_template,
    tool_personal_schedule,
    tool_sports_encyclopedia,
    tool_visible_tournaments,
)
from audit.services import record
from leave.models import LeaveRequest, LeaveStatus
from matches import services as match_services
from matches.models import STAFF_ROLES, Fixture, Registration
from org.models import Role, User
from org.permissions import require_role

MAX_DRAFT_MATCHES = 12
FORBIDDEN_STATE_KEYS = {"status", "applied_at", "published", "schedule_published", "result_published"}
COURT_SPLIT_RE = re.compile(r"[,，;\n；]+")


class WorkflowError(Exception):
    pass


def _enforce_rate_limit(user, endpoint, ip):
    try:
        return check_rate_limit(user)
    except RateLimitExceeded:
        record(
            actor=user,
            action="ai_rate_limited",
            ip=ip,
            after=f"endpoint={endpoint}",
        )
        raise


def _parse_courts(courts_text):
    raw_items = COURT_SPLIT_RE.split((courts_text or "").strip())
    courts = []
    seen = set()
    for item in raw_items:
        name = item.strip()
        if not name:
            continue
        if len(name) > 40:
            raise WorkflowError("单个场地名称不能超过 40 字")
        if name not in seen:
            seen.add(name)
            courts.append(name)
    if not courts:
        raise WorkflowError("请至少填写 1 片可用场地")
    if len(courts) > 8:
        raise WorkflowError("单次智能排赛最多配置 8 片场地")
    return courts


def _parse_iso_datetime(value, tz):
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        dt = parse_datetime(value.strip())
    else:
        dt = None
    if dt is None:
        return None
    if timezone.is_naive(dt):
        return timezone.make_aware(dt, tz)
    return dt.astimezone(tz)


def _format_local_iso(dt, tz):
    return dt.astimezone(tz).strftime("%Y-%m-%dT%H:%M:%S")


def _format_local_display(dt, tz):
    return dt.astimezone(tz).strftime("%Y-%m-%d %H:%M")


def _has_time_conflict(busy_times, candidate_time, window_minutes):
    delta = timedelta(minutes=window_minutes)
    for entry in busy_times:
        existing, spacing = entry if isinstance(entry, tuple) else (entry, 0)
        if abs(candidate_time - existing) < max(delta, timedelta(minutes=spacing)):
            return True
    return False


def _collect_platform_conflicts(exclude_fixture_id=None):
    busy_users = defaultdict(list)
    busy_courts = set()
    qs = Fixture.objects.filter(scheduled_at__isnull=False)
    if exclude_fixture_id is not None:
        qs = qs.exclude(pk=exclude_fixture_id)
    for row in qs.values("player_a_id", "player_b_id", "referee_id", "court", "scheduled_at", "interval_minutes"):
        when = (row["scheduled_at"], row["interval_minutes"])
        busy_users[row["player_a_id"]].append(when)
        busy_users[row["player_b_id"]].append(when)
        if row["referee_id"]:
            busy_users[row["referee_id"]].append(when)
        if row["court"]:
            busy_courts.add((row["court"], when))

    # TM-03 & TM-15: Only read applicant_id and fixture scheduled_at, NEVER LeaveRequest.reason.
    leave_qs = LeaveRequest.objects.filter(
        status=LeaveStatus.APPROVED,
        original_start__isnull=False,
    ).values_list("applicant_id", "original_start")
    for applicant_id, when in leave_qs:
        busy_users[applicant_id].append(when)
    return busy_users, busy_courts


def _court_busy(slots, court, when, minutes):
    return any(name.casefold() == court.casefold() and _has_time_conflict([start], when, minutes)
               for name, start in slots)


def validate_schedule_proposals(
    raw_matches,
    *,
    registered_map,
    referee_map,
    allowed_courts,
    interval_minutes,
    existing_pairs,
    busy_users,
    busy_courts,
    tz,
):
    """服务端强 Schema 与冲突不变量校验：拦截大模型幻觉 ID、非法裁判与撞车场次（TM-15）。"""
    if not isinstance(raw_matches, list):
        return []
    allowed_court_set = set(allowed_courts)
    seen_pairs = set(existing_pairs)
    local_busy_users = defaultdict(list, {uid: list(times) for uid, times in busy_users.items()})
    local_busy_courts = set(busy_courts)
    validated = []

    for item in raw_matches:
        if len(validated) >= MAX_DRAFT_MATCHES:
            break
        if not isinstance(item, dict):
            continue
        try:
            player_a_id = int(item.get("player_a_id"))
            player_b_id = int(item.get("player_b_id"))
        except (TypeError, ValueError, OverflowError):
            continue
        if player_a_id == player_b_id:
            continue
        if player_a_id not in registered_map or player_b_id not in registered_map:
            continue
        pair_key = frozenset((player_a_id, player_b_id))
        if pair_key in seen_pairs:
            continue

        raw_ref = item.get("referee_id")
        referee_id = None
        if raw_ref not in (None, "", 0, "0"):
            try:
                candidate_ref = int(raw_ref)
            except (TypeError, ValueError, OverflowError):
                continue
            if candidate_ref not in referee_map:
                continue
            referee_id = candidate_ref

        court = str(item.get("court") or "").strip()
        if not court or len(court) > 40 or court not in allowed_court_set:
            continue

        try:
            scheduled_at = _parse_iso_datetime(item.get("scheduled_at"), tz)
        except (ValueError, OverflowError):
            continue
        if scheduled_at is None:
            continue

        if _court_busy(local_busy_courts, court, scheduled_at, interval_minutes):
            continue
        if _has_time_conflict(local_busy_users[player_a_id], scheduled_at, interval_minutes):
            continue
        if _has_time_conflict(local_busy_users[player_b_id], scheduled_at, interval_minutes):
            continue
        if referee_id is not None and _has_time_conflict(
            local_busy_users[referee_id], scheduled_at, interval_minutes
        ):
            continue

        reason = sanitize_output(str(item.get("reason") or "无时段/场地/人员冲突"), max_length=140)
        seen_pairs.add(pair_key)
        local_busy_courts.add((court, scheduled_at))
        local_busy_users[player_a_id].append(scheduled_at)
        local_busy_users[player_b_id].append(scheduled_at)
        if referee_id is not None:
            local_busy_users[referee_id].append(scheduled_at)

        validated.append(
            {
                "player_a_id": player_a_id,
                "player_a_name": registered_map[player_a_id],
                "player_b_id": player_b_id,
                "player_b_name": registered_map[player_b_id],
                "referee_id": referee_id,
                "referee_name": referee_map[referee_id] if referee_id else "空缺（发布后可认领）",
                "court": court,
                "scheduled_at": _format_local_iso(scheduled_at, tz),
                "scheduled_display": _format_local_display(scheduled_at, tz),
                "reason": reason or "无时段/场地/人员冲突",
            }
        )
    return validated


def _solve_deterministic_schedule(
    *,
    player_ids,
    registered_map,
    referee_ids,
    referee_map,
    courts,
    start_time,
    interval_minutes,
    pairing_mode,
    assign_referees,
    existing_pairs,
    busy_users,
    busy_courts,
    tz,
):
    candidate_pairs = []
    if pairing_mode == "single_round":
        used = set()
        for a_id, b_id in combinations(player_ids, 2):
            if a_id in used or b_id in used:
                continue
            if frozenset((a_id, b_id)) in existing_pairs:
                continue
            candidate_pairs.append((a_id, b_id))
            used.add(a_id)
            used.add(b_id)
            if len(candidate_pairs) >= MAX_DRAFT_MATCHES:
                break
    else:
        for a_id, b_id in combinations(player_ids, 2):
            if frozenset((a_id, b_id)) in existing_pairs:
                continue
            candidate_pairs.append((a_id, b_id))
            if len(candidate_pairs) >= MAX_DRAFT_MATCHES:
                break

    if not candidate_pairs:
        return []

    local_busy_users = defaultdict(list, {uid: list(times) for uid, times in busy_users.items()})
    local_busy_courts = set(busy_courts)
    ref_load = defaultdict(int)
    proposals = []

    for a_id, b_id in candidate_pairs:
        chosen_slot = None
        chosen_court = None
        chosen_ref = None
        for step in range(48):
            slot_time = start_time + timedelta(minutes=interval_minutes * step)
            if _has_time_conflict(local_busy_users[a_id], slot_time, interval_minutes):
                continue
            if _has_time_conflict(local_busy_users[b_id], slot_time, interval_minutes):
                continue
            free_court = next((c for c in courts if not _court_busy(local_busy_courts, c, slot_time, interval_minutes)), None)
            if free_court is None:
                continue
            if assign_referees and referee_ids:
                free_refs = [
                    r_id
                    for r_id in referee_ids
                    if not _has_time_conflict(local_busy_users[r_id], slot_time, interval_minutes)
                ]
                if free_refs:
                    chosen_ref = min(free_refs, key=lambda r_id: (ref_load[r_id], r_id))
            chosen_slot = slot_time
            chosen_court = free_court
            break

        if chosen_slot is None:
            continue

        local_busy_courts.add((chosen_court, chosen_slot))
        local_busy_users[a_id].append(chosen_slot)
        local_busy_users[b_id].append(chosen_slot)
        if chosen_ref is not None:
            local_busy_users[chosen_ref].append(chosen_slot)
            ref_load[chosen_ref] += 1

        reason = (
            f"时段无冲突，场地 {chosen_court} 空闲"
            + (f"，已均衡指派主裁 {referee_map[chosen_ref]}" if chosen_ref else "，主裁留空待认领")
        )
        proposals.append(
            {
                "player_a_id": a_id,
                "player_a_name": registered_map[a_id],
                "player_b_id": b_id,
                "player_b_name": registered_map[b_id],
                "referee_id": chosen_ref,
                "referee_name": referee_map[chosen_ref] if chosen_ref else "空缺（发布后可认领）",
                "court": chosen_court,
                "scheduled_at": _format_local_iso(chosen_slot, tz),
                "scheduled_display": _format_local_display(chosen_slot, tz),
                "reason": reason,
            }
        )
    return proposals


def generate_schedule_draft(staff, tournament, params, ip=None):
    """Workflow 1A：生成无冲突 AI 排赛草案（对 Fixture 零写权，待人工勾选确认）。"""
    require_role(staff, *STAFF_ROLES)
    if not tournament.published:
        raise WorkflowError("请先发布赛事后再使用 AI 智能排赛")
    _enforce_rate_limit(staff, "schedule_plan", ip)

    tz = timezone.get_current_timezone()
    start_time = _parse_iso_datetime(params.get("start_time"), tz)
    if start_time:
        start_time = start_time.replace(microsecond=0)
    if start_time is None:
        raise WorkflowError("请填写有效的首个场次开始时间")
    try:
        interval_minutes = int(params.get("interval_minutes", 60))
    except (TypeError, ValueError) as exc:
        raise WorkflowError("场次间隔须为 15 至 240 的整数分钟") from exc
    if interval_minutes < 15 or interval_minutes > 240:
        raise WorkflowError("场次间隔须为 15 至 240 分钟")

    courts = _parse_courts(params.get("courts_text", ""))
    pairing_mode = params.get("pairing_mode", "round_robin")
    if pairing_mode not in {"round_robin", "single_round"}:
        raise WorkflowError("请选择有效的对阵编排模式")
    assign_referees = bool(params.get("assign_referees", True))

    registrations = list(
        Registration.objects.filter(
            tournament=tournament,
            player__role=Role.PLAYER,
            player__is_active=True,
        )
        .select_related("player")
        .order_by("player__username")
    )
    if len(registrations) < 2:
        raise WorkflowError("至少需要 2 名已报名选手才能生成 AI 排赛草案")

    player_ids = [reg.player_id for reg in registrations]
    registered_map = {reg.player_id: reg.player.username for reg in registrations}

    referees = list(User.objects.filter(role=Role.REFEREE, is_active=True).order_by("username"))
    referee_ids = [ref.pk for ref in referees]
    referee_map = {ref.pk: ref.username for ref in referees}

    existing_pairs = {
        frozenset((a_id, b_id))
        for a_id, b_id in Fixture.objects.filter(tournament=tournament).values_list("player_a_id", "player_b_id")
    }
    busy_users, busy_courts = _collect_platform_conflicts()

    deterministic = _solve_deterministic_schedule(
        player_ids=player_ids,
        registered_map=registered_map,
        referee_ids=referee_ids,
        referee_map=referee_map,
        courts=courts,
        start_time=start_time,
        interval_minutes=interval_minutes,
        pairing_mode=pairing_mode,
        assign_referees=assign_referees,
        existing_pairs=existing_pairs,
        busy_users=busy_users,
        busy_courts=busy_courts,
        tz=tz,
    )
    if not deterministic:
        raise WorkflowError("当前已报名选手的可用对阵已全部排完，或所选时段均存在冲突")

    proposals = deterministic
    engine_mode = "local_engine"
    mode_label = "单循环" if pairing_mode == "round_robin" else "首轮两两配对"
    summary = (
        f"「{tournament.name}」共有 {len(player_ids)} 名选手报名，"
        f"按「{mode_label}」模式生成 {len(proposals)} 场无时段/场地/人员冲突的赛程草案（间隔 {interval_minutes} 分钟）。"
        f"请核对对阵和时间，勾选需要保存的场次。"
    )

    if is_live_llm_configured():
        prompt_payload = {
            "tournament": tournament.name,
            "sport": tournament.sport_label,
            "pairing_mode": pairing_mode,
            "assign_referees": assign_referees,
            "interval_minutes": interval_minutes,
            "courts": courts,
            "players": [{"id": pid, "username": registered_map[pid]} for pid in player_ids],
            "referees": (
                [{"id": rid, "username": referee_map[rid]} for rid in referee_ids]
                if assign_referees
                else []
            ),
            "baseline_schedule": [
                {
                    "player_a_id": p["player_a_id"],
                    "player_b_id": p["player_b_id"],
                    "referee_id": p["referee_id"],
                    "court": p["court"],
                    "scheduled_at": p["scheduled_at"],
                }
                for p in deterministic
            ],
        }
        messages = [
            {
                "role": "system",
                "content": (
                    "你是校园体育赛事排赛优化助手。只能使用提供的 players、referees、courts 和合法时间，"
                    "assign_referees 为 false 表示不预分配裁判，不能推断无人可用。"
                    "严格输出 JSON：{\"summary\": \"...\", \"matches\": [{\"player_a_id\": 1, \"player_b_id\": 2, "
                    "\"referee_id\": null, \"court\": \"一号场\", \"scheduled_at\": \"YYYY-MM-DDTHH:MM:SS\", \"reason\": \"...\"}]}"
                ),
            },
            {"role": "user", "content": json.dumps(prompt_payload, ensure_ascii=False)},
        ]
        try:
            raw_content = call_chat_completion(messages, temperature=0.1, max_tokens=1000)
        except LLMGatewayError:
            raw_content = None
        if raw_content:
            parsed = extract_json_object(raw_content)
            if parsed and isinstance(parsed.get("matches"), list):
                validated = validate_schedule_proposals(
                    parsed["matches"],
                    registered_map=registered_map,
                    referee_map=referee_map,
                    allowed_courts=courts,
                    interval_minutes=interval_minutes,
                    existing_pairs=existing_pairs,
                    busy_users=busy_users,
                    busy_courts=busy_courts,
                    tz=tz,
                )
                expected_pairs = {frozenset((p["player_a_id"], p["player_b_id"])) for p in deterministic}
                actual_pairs = {frozenset((p["player_a_id"], p["player_b_id"])) for p in validated}
                # Never accept a truncated draw or a slot outside the requested grid.
                if validated and expected_pairs == actual_pairs and all(
                    start_time <= (at := _parse_iso_datetime(p["scheduled_at"], tz))
                    < start_time + timedelta(minutes=48 * interval_minutes)
                    and (at - start_time) % timedelta(minutes=interval_minutes) == timedelta(0)
                    and (assign_referees or p["referee_id"] is None)
                    for p in validated
                ):
                    proposals = validated
                    engine_mode = "live_llm"
                    llm_summary = sanitize_output(str(parsed.get("summary") or ""), max_length=400)
                    if not assign_referees:
                        summary += " 本次未预分配裁判，发布后可认领。"
                        for proposal in proposals:
                            proposal["reason"] = "人员和场地已核对，发布后由裁判认领。"
                    elif llm_summary:
                        summary = llm_summary

    with transaction.atomic():
        AIWorkflowDraft.objects.filter(
            tournament=tournament,
            workflow_type=AIWorkflowDraft.WorkflowType.SCHEDULE_PLAN,
            status=AIWorkflowDraft.Status.PENDING,
        ).update(status=AIWorkflowDraft.Status.DISCARDED)
        draft = AIWorkflowDraft.objects.create(
            workflow_type=AIWorkflowDraft.WorkflowType.SCHEDULE_PLAN,
            status=AIWorkflowDraft.Status.PENDING,
            tournament=tournament,
            created_by=staff,
            engine_mode=engine_mode,
            interval_minutes=interval_minutes,
            summary=summary,
            proposals_json=proposals,
        )
        AIAssistantLog.objects.create(
            user=staff,
            endpoint="schedule_plan",
            prompt_preview=f"智能排赛：{tournament.name}（{mode_label}，{len(courts)}片场地）"[:200],
            response_text=summary,
            tools_used="schedule_conflict_solver",
            engine_mode=engine_mode,
        )
        record(
            actor=staff,
            action="ai_schedule_draft",
            ip=ip,
            after=f"draft={draft.pk} tournament={tournament.pk} count={len(proposals)} mode={engine_mode}",
        )
    return draft


def _active_applicants(fixture):
    return set(LeaveRequest.objects.filter(
        fixture=fixture, status=LeaveStatus.APPROVED, original_start=fixture.scheduled_at,
        applicant_id__in=[fixture.player_a_id, fixture.player_b_id, fixture.referee_id],
    ).values_list("applicant_id", flat=True))


def reassignment_revision(fixture, applicants=None):
    from hashlib import sha256
    if applicants is None:
        applicants = _active_applicants(fixture)
    return sha256(f"{fixture.revision}:{sorted(applicants)}".encode()).hexdigest()


def generate_reassignment_draft(staff, fixture, ip=None):
    """Workflow 1B：请假获批后 AI 替补调赛草案（严格隐私最小化，绝不读取 LeaveRequest.reason）。"""
    require_role(staff, *STAFF_ROLES)
    if not fixture.tournament.published:
        raise WorkflowError("所属赛事尚未发布")
    if fixture.result_published:
        raise WorkflowError("已发布赛果的场次不能调赛")
    _enforce_rate_limit(staff, "leave_reassignment", ip)

    approved_leaves = _active_applicants(fixture)
    if not approved_leaves:
        raise WorkflowError("本场暂无已批准的请假单，无需生成请假替补调赛草案")

    tz = timezone.get_current_timezone()
    base_time = fixture.scheduled_at or (timezone.now().replace(minute=0, second=0, microsecond=0) + timedelta(hours=2))
    court = fixture.court or "一号场"
    busy_users, busy_courts = _collect_platform_conflicts(exclude_fixture_id=fixture.pk)
    leave_applicant_ids = approved_leaves
    ref_on_leave = fixture.referee_id in leave_applicant_ids
    player_a_on_leave = fixture.player_a_id in leave_applicant_ids
    player_b_on_leave = fixture.player_b_id in leave_applicant_ids

    referees = list(User.objects.filter(role=Role.REFEREE, is_active=True).order_by("username"))
    referee_map = {r.pk: r.username for r in referees}
    free_refs = [
        r for r in referees
        if r.pk != fixture.referee_id
        and r.pk not in leave_applicant_ids
        and not _has_time_conflict(busy_users[r.pk], base_time, 120)
    ]

    proposals = []

    if ref_on_leave and not (player_a_on_leave or player_b_on_leave):
        for alt_ref in free_refs[:2]:
            proposals.append(
                {
                    "title": f"方案 {len(proposals) + 1}：更换主裁为 {alt_ref.username}（保持原时间场地）",
                    "strategy": "swap_referee",
                    "player_a_id": fixture.player_a_id,
                    "player_a_name": fixture.player_a.username,
                    "player_b_id": fixture.player_b_id,
                    "player_b_name": fixture.player_b.username,
                    "referee_id": alt_ref.pk,
                    "referee_name": alt_ref.username,
                    "court": court,
                    "scheduled_at": _format_local_iso(base_time, tz),
                    "scheduled_display": _format_local_display(base_time, tz),
                    "reason": f"主裁 {alt_ref.username} 在该时段前后 2 小时内无执裁冲突，可零影响接替执裁。",
                }
            )
        # Also offer time shift + free referee (or open claim)
        shifted = _find_next_free_slot(
            base_time,
            court,
            [fixture.player_a_id, fixture.player_b_id],
            busy_users,
            busy_courts,
            step_hours=2,
        )
        if shifted is not None:
            shift_ref = next(
                (
                    r for r in referees
                    if r.pk not in leave_applicant_ids and not _has_time_conflict(busy_users[r.pk], shifted, 120)
                ),
                None,
            )
            proposals.append(
                {
                    "title": f"方案 {len(proposals) + 1}：顺延至 {_format_local_display(shifted, tz)}"
                    + (f" 并指派 {shift_ref.username}" if shift_ref else " 并置主裁为空缺待认领"),
                    "strategy": "reschedule_referee",
                    "player_a_id": fixture.player_a_id,
                    "player_a_name": fixture.player_a.username,
                    "player_b_id": fixture.player_b_id,
                    "player_b_name": fixture.player_b.username,
                    "referee_id": shift_ref.pk if shift_ref else None,
                    "referee_name": shift_ref.username if shift_ref else "空缺（发布后可认领）",
                    "court": court,
                    "scheduled_at": _format_local_iso(shifted, tz),
                    "scheduled_display": _format_local_display(shifted, tz),
                    "reason": "顺延比赛时段避开原执裁请假窗口，并确保参赛双方及场地无冲突。",
                }
            )

    if player_a_on_leave or player_b_on_leave:
        registrations = list(
            Registration.objects.filter(
                tournament=fixture.tournament,
                player__role=Role.PLAYER,
                player__is_active=True,
            )
            .exclude(player_id__in={fixture.player_a_id, fixture.player_b_id, *leave_applicant_ids})
            .select_related("player")
            .order_by("player__username")
        )
        free_subs = [
            reg.player
            for reg in registrations
            if not _has_time_conflict(busy_users[reg.player_id], base_time, 120)
        ]
        # A single substitution cannot cover two absent players.
        if player_a_on_leave and player_b_on_leave:
            free_subs = []
        for sub in free_subs[:2]:
            new_a = sub if player_a_on_leave else fixture.player_a
            new_b = sub if (player_b_on_leave and not player_a_on_leave) else fixture.player_b
            if new_a.pk == new_b.pk:
                continue
            keep_ref_id = fixture.referee_id
            if ref_on_leave:
                keep_ref_id = free_refs[0].pk if free_refs else None
            proposals.append(
                {
                    "title": f"方案 {len(proposals) + 1}：由已报名选手 {sub.username} 替补出战"
                    + (f"，主裁改为 {referee_map[keep_ref_id]}" if ref_on_leave and keep_ref_id
                       else "，主裁待认领" if ref_on_leave else ""),
                    "strategy": "swap_player",
                    "player_a_id": new_a.pk,
                    "player_a_name": new_a.username,
                    "player_b_id": new_b.pk,
                    "player_b_name": new_b.username,
                    "referee_id": keep_ref_id,
                    "referee_name": referee_map.get(keep_ref_id, "空缺（发布后可认领）") if keep_ref_id else "空缺（发布后可认领）",
                    "court": court,
                    "scheduled_at": _format_local_iso(base_time, tz),
                    "scheduled_display": _format_local_display(base_time, tz),
                    "reason": f"选手 {sub.username} 已报名本赛事且当前时段空闲，可直接替补保证按期开赛。",
                }
            )
        shifted = _find_next_free_slot(
            base_time,
            court,
            [fixture.player_a_id, fixture.player_b_id],
            busy_users,
            busy_courts,
            step_hours=2,
        )
        if shifted is not None:
            keep_ref_id = next((r.pk for r in referees if r.pk not in leave_applicant_ids
                                and not _has_time_conflict(busy_users[r.pk], shifted, 120)), None) if ref_on_leave else None
            if fixture.referee_id and not ref_on_leave and not _has_time_conflict(busy_users[fixture.referee_id], shifted, 120):
                keep_ref_id = fixture.referee_id
            proposals.append(
                {
                    "title": f"方案 {len(proposals) + 1}：保留原对阵双方，顺延至 {_format_local_display(shifted, tz)}",
                    "strategy": "reschedule_match",
                    "player_a_id": fixture.player_a_id,
                    "player_a_name": fixture.player_a.username,
                    "player_b_id": fixture.player_b_id,
                    "player_b_name": fixture.player_b.username,
                    "referee_id": keep_ref_id,
                    "referee_name": referee_map.get(keep_ref_id, "空缺（发布后可认领）") if keep_ref_id else "空缺（发布后可认领）",
                    "court": court,
                    "scheduled_at": _format_local_iso(shifted, tz),
                    "scheduled_display": _format_local_display(shifted, tz),
                    "reason": "保留原选手对阵公平性，将比赛顺延至下一个无冲突空闲时段。",
                }
            )

    proposals = [
        p for p in proposals
        if _parse_iso_datetime(p["scheduled_at"], tz) != base_time
        or not leave_applicant_ids.intersection((p["player_a_id"], p["player_b_id"], p["referee_id"]))
    ][:3]
    if not proposals:
        raise WorkflowError("暂未找到满足冲突约束的自动调赛方案，请使用手动「调整场次」")

    affected_roles = []
    if ref_on_leave:
        affected_roles.append("主裁")
    if player_a_on_leave or player_b_on_leave:
        affected_roles.append("参赛选手")
    summary = (
        f"第 {fixture.pk} 场的{'、'.join(affected_roles)}已获准请假。"
        f"有 {len(proposals)} 种调整方案，请核实到场情况后选择。"
    )
    engine_mode = "local_engine"

    if is_live_llm_configured():
        # Strictly anonymized summary enhancement: ZERO LeaveRequest.reason sent!
        prompt_payload = {
            "fixture_id": fixture.pk,
            "affected_roles": affected_roles,
            "options": [
                {
                    "title": p["title"],
                    "strategy": p["strategy"],
                    "referee": p["referee_name"],
                    "scheduled_at": p["scheduled_at"],
                    "court": p["court"],
                }
                for p in proposals
            ],
        }
        messages = [
            {
                "role": "system",
                "content": "你是校园赛事调赛顾问。请根据给定的已校验候选方案输出简洁中文建议 JSON：{\"summary\": \"...\"}，不要编造任何未提供的信息。",
            },
            {"role": "user", "content": json.dumps(prompt_payload, ensure_ascii=False)},
        ]
        try:
            raw_content = call_chat_completion(messages, temperature=0.2, max_tokens=260)
        except LLMGatewayError:
            raw_content = None
        if raw_content:
            parsed = extract_json_object(raw_content)
            if parsed and isinstance(parsed.get("summary"), str) and parsed["summary"].strip():
                summary = sanitize_output(parsed["summary"], max_length=400)
                engine_mode = "live_llm"

    with transaction.atomic():
        AIWorkflowDraft.objects.filter(
            target_fixture=fixture,
            workflow_type=AIWorkflowDraft.WorkflowType.LEAVE_REASSIGNMENT,
            status=AIWorkflowDraft.Status.PENDING,
        ).update(status=AIWorkflowDraft.Status.DISCARDED)
        draft = AIWorkflowDraft.objects.create(
            workflow_type=AIWorkflowDraft.WorkflowType.LEAVE_REASSIGNMENT,
            status=AIWorkflowDraft.Status.PENDING,
            tournament=fixture.tournament,
            target_fixture=fixture,
            source_revision=reassignment_revision(fixture, approved_leaves),
            created_by=staff,
            engine_mode=engine_mode,
            summary=summary,
            proposals_json=proposals,
        )
        AIAssistantLog.objects.create(
            user=staff,
            endpoint="leave_reassignment",
            prompt_preview=f"请假调赛建议：场次 #{fixture.pk}（{fixture.tournament.name}）"[:200],
            response_text=summary,
            tools_used="reassignment_solver",
            engine_mode=engine_mode,
        )
        record(
            actor=staff,
            action="ai_reassignment_draft",
            ip=ip,
            after=f"draft={draft.pk} fixture={fixture.pk} options={len(proposals)} mode={engine_mode}",
        )
    return draft


def _find_next_free_slot(base_time, court, participant_ids, busy_users, busy_courts, *, step_hours=2):
    for step in range(1, 25):
        candidate = base_time + timedelta(hours=step_hours * step)
        if _court_busy(busy_courts, court, candidate, 90):
            continue
        if any(_has_time_conflict(busy_users[uid], candidate, 90) for uid in participant_ids):
            continue
        return candidate
    return None


def apply_workflow_draft(staff, draft, selected_indices, payload, ip=None):
    """Human-in-the-Loop 人工确认落库：校验防篡改、防重复应用，事务内复用 matches.services.save_fixture。"""
    require_role(staff, *STAFF_ROLES)
    if FORBIDDEN_STATE_KEYS.intersection(payload):
        raise WorkflowError("请求不得携带目标状态参数")

    proposals = draft.proposals_json if isinstance(draft.proposals_json, list) else []
    if not proposals:
        raise WorkflowError("草案中不存在可执行方案")

    clean_indices = []
    seen = set()
    for raw_idx in selected_indices:
        try:
            idx = int(raw_idx)
        except (TypeError, ValueError) as exc:
            raise WorkflowError("所选方案编号无效") from exc
        if idx < 0 or idx >= len(proposals):
            raise WorkflowError("所选方案编号超出范围")
        if idx not in seen:
            seen.add(idx)
            clean_indices.append(idx)
    if not clean_indices:
        raise WorkflowError("请至少勾选一项草案方案后再确认落库")

    tz = timezone.get_current_timezone()

    with transaction.atomic():
        updated = AIWorkflowDraft.objects.filter(
            pk=draft.pk,
            status=AIWorkflowDraft.Status.PENDING,
        ).update(
            status=AIWorkflowDraft.Status.APPLIED,
            applied_at=timezone.now(),
        )
        if not updated:
            raise WorkflowError("该草案已处理，不能重复确认落库")

        if draft.workflow_type == AIWorkflowDraft.WorkflowType.SCHEDULE_PLAN:
            created_ids = []
            for idx in clean_indices:
                item = proposals[idx]
                player_a = User.objects.filter(pk=item.get("player_a_id")).first()
                player_b = User.objects.filter(pk=item.get("player_b_id")).first()
                referee = (
                    User.objects.filter(pk=item.get("referee_id")).first()
                    if item.get("referee_id")
                    else None
                )
                scheduled_at = _parse_iso_datetime(item.get("scheduled_at"), tz)
                if not player_a or not player_b or scheduled_at is None or (item.get("referee_id") and not referee):
                    raise WorkflowError("草案包含无效的选手或时间字段，已中止落库")
                try:
                    fixture = match_services.save_fixture(
                        staff,
                        draft.tournament,
                        player_a=player_a,
                        player_b=player_b,
                        referee=referee,
                        court=str(item.get("court") or ""),
                        scheduled_at=scheduled_at,
                        interval_minutes=draft.interval_minutes,
                        unique_pair=True,
                        ip=ip,
                    )
                except match_services.MatchError as exc:
                    raise WorkflowError(str(exc)) from exc
                created_ids.append(fixture.pk)
            record(
                actor=staff,
                action="ai_schedule_apply",
                ip=ip,
                before="pending",
                after=f"draft={draft.pk} applied={len(created_ids)} fixtures={created_ids}",
            )
            draft.refresh_from_db()
            return {"created_ids": created_ids, "count": len(created_ids)}

        if draft.workflow_type == AIWorkflowDraft.WorkflowType.LEAVE_REASSIGNMENT:
            if len(clean_indices) != 1:
                raise WorkflowError("请仅选择 1 套调赛方案执行")
            if draft.target_fixture_id is None:
                raise WorkflowError("调赛草案缺少目标场次")
            target_fixture = Fixture.objects.select_related("tournament").filter(
                pk=draft.target_fixture_id
            ).first()
            if target_fixture is None:
                raise WorkflowError("目标场次不存在")
            if (draft.source_revision != reassignment_revision(target_fixture)
                    or payload.get("revision", draft.source_revision) != draft.source_revision):
                raise WorkflowError("比赛或请假情况已更新，请重新生成调赛建议")
            item = proposals[clean_indices[0]]
            player_a = User.objects.filter(pk=item.get("player_a_id")).first()
            player_b = User.objects.filter(pk=item.get("player_b_id")).first()
            referee = (
                User.objects.filter(pk=item.get("referee_id")).first()
                if item.get("referee_id")
                else None
            )
            scheduled_at = _parse_iso_datetime(item.get("scheduled_at"), tz)
            if not player_a or not player_b or scheduled_at is None or (item.get("referee_id") and not referee):
                raise WorkflowError("调赛方案包含无效的选手或时间字段")
            try:
                updated_fixture = match_services.save_fixture(
                    staff,
                    draft.tournament,
                    player_a=player_a,
                    player_b=player_b,
                    referee=referee,
                    court=str(item.get("court") or ""),
                    scheduled_at=scheduled_at,
                    fixture=target_fixture,
                    interval_minutes=90,
                    ip=ip,
                )
            except match_services.MatchError as exc:
                raise WorkflowError(str(exc)) from exc
            record(
                actor=staff,
                action="ai_reassignment_apply",
                ip=ip,
                before="pending",
                after=f"draft={draft.pk} fixture={updated_fixture.pk} option={clean_indices[0]}",
            )
            draft.refresh_from_db()
            return {"fixture_id": updated_fixture.pk}

        raise WorkflowError("不支持的草案类型")


def discard_workflow_draft(staff, draft, payload, ip=None):
    require_role(staff, *STAFF_ROLES)
    if FORBIDDEN_STATE_KEYS.intersection(payload):
        raise WorkflowError("请求不得携带目标状态参数")
    with transaction.atomic():
        updated = AIWorkflowDraft.objects.filter(
            pk=draft.pk,
            status=AIWorkflowDraft.Status.PENDING,
        ).update(status=AIWorkflowDraft.Status.DISCARDED)
        if not updated:
            raise WorkflowError("该草案已处理，无法重复放弃")
        record(
            actor=staff,
            action="ai_draft_discard",
            ip=ip,
            before="pending",
            after=f"draft={draft.pk} discarded",
        )
    draft.refresh_from_db()
    return draft


def _select_tools_for_question(user, question):
    """基于问题意图编排受控只读工具，始终强制传入服务端 request.user。"""
    q = question.lower()
    tool_outputs = {}
    tools_used = []
    detected_sport = detect_sport_slug(q)

    personal_leave = any(kw in q for kw in ("请假", "请个假", "请了假", "事由", "病假", "事假", "leave request", "请假单"))
    if user.role not in STAFF_ROLES and (personal_leave or "起草" in q or "文案" in q):
        if any(kw in q for kw in ("批", "通过", "驳回", "结果", "状态", "进度", "查询", "记录", "提交了吗")):
            leaves = LeaveRequest.objects.filter(applicant=user).order_by("-pk")[:5]
            return ["leave_status"], {"leave_status": [
                f"第{item.fixture_id}场 · {item.get_status_display()}" for item in leaves
            ]}
        return ["leave_draft"], {"leave_draft": tool_leave_reason_template(user, question)}
    wants_personal = any(
        kw in q
        for kw in (
            "我的", "本人", "赛程", "报名记录", "已报名", "执裁", "认领",
            "排赛", "调赛", "统计", "待处理", "下一场",
        )
    ) or bool(re.search(r"我.{0,6}(报|参|赛|打|裁)", q))
    wants_tournaments = any(kw in q for kw in ("比赛", "赛事", "开放", "报名", "赛制", "参赛", "哪些"))
    wants_sports = bool(detected_sport) or any(
        kw in q for kw in ("规则", "计分", "装备", "球拍", "器材", "场地", "入门", "零基础", "社团", "介绍", "科普", "运动")
    )

    if wants_personal:
        tool_outputs["my_schedule"] = tool_personal_schedule(user)
        tools_used.append("my_schedule")
    if wants_tournaments:
        tool_outputs["visible_tournaments"] = tool_visible_tournaments(
            user, sport_slug=detected_sport,
            open_only=any(word in q for word in ("开放报名", "可以报名", "能报名", "正在报名")),
        )
        tools_used.append("visible_tournaments")
    if wants_sports or not tools_used:
        tool_outputs["sports_guide"] = tool_sports_encyclopedia(question)
        tools_used.append("sports_guide")
        if not wants_tournaments and detected_sport:
            tool_outputs["visible_tournaments"] = tool_visible_tournaments(user, sport_slug=detected_sport)
            tools_used.append("visible_tournaments")

    return tools_used, tool_outputs


def _synthesize_local_answer(user, tool_outputs):
    sections = []

    if "sports_guide" in tool_outputs:
        data = tool_outputs["sports_guide"]
        items = data.get("items", [])
        if data.get("matched_specific") and items:
            first = items[0]
            sections.append(
                f"【{first['name']}（{first['english_name']}）校园导览】\n"
                f"· 上手难度：{first['difficulty']} | 归属社团：{first['club_name']}\n"
                f"· 一句话介绍：{first['tagline']}\n"
                f"· 核心计分规则：{first['rules_summary']}\n"
                f"· 新手装备指南：{first['equipment_guide']}\n"
                f"· 校内场地分布：{first['campus_venues']}"
            )
            if first.get("club_intro"):
                sections.append(f"【社团活动说明】\n{first['club_intro']}")
        elif items:
            lines = [
                f"· {item['name']}（{item['difficulty']}）：{item['tagline']} — 场地：{item['campus_venues']}"
                for item in items
            ]
            sections.append("【校园运动百科一览】\n" + "\n".join(lines))

    if "visible_tournaments" in tool_outputs:
        events = tool_outputs["visible_tournaments"].get("items", [])
        if events:
            lines = []
            for ev in events:
                extra = f" | 赛制：{ev['format_note']}" if ev["format_note"] else ""
                club = f" | 承办：{ev['host_club']}" if ev["host_club"] else ""
                if ev["registered"]:
                    extra += " | 已报名"
                lines.append(
                    f"· [{ev['sport_label']}] {ev['name']}（{ev['phase_label']}，报名：{ev['signup_start']} ~ {ev['signup_end']}{club}{extra}）"
                )
            sections.append("【当前权限可见赛事】\n" + "\n".join(lines))
        else:
            sections.append("【当前权限可见赛事】\n当前暂无匹配的已发布赛事，可前往「赛事中心」持续关注最新安排。")

    if "my_schedule" in tool_outputs:
        sched = tool_outputs["my_schedule"]
        role = sched.get("role")
        if role == Role.PLAYER:
            regs = sched.get("registrations", [])
            fixtures = sched.get("fixtures", [])
            reg_lines = [f"· {r['tournament_name']}（{r['sport_label']}）" for r in regs] or ["· 暂无报名记录"]
            fix_lines = [
                f"· #{f['id']} {f['tournament_name']}：对阵 {f['opponent']} | {f['scheduled_at']} @ {f['court']}（主裁：{f['referee']}，{f['status']}）"
                for f in fixtures
            ] or ["· 暂无已发布的个人赛程"]
            sections.append("【我的报名与个人赛程】\n报名记录：\n" + "\n".join(reg_lines) + "\n赛程安排：\n" + "\n".join(fix_lines))
        elif role == Role.REFEREE:
            assigned = sched.get("assigned", [])
            vacant = sched.get("vacant", [])
            a_lines = [
                f"· #{f['id']} {f['tournament_name']}：{f['matchup']} | {f['scheduled_at']} @ {f['court']}（{f['status']}）"
                for f in assigned
            ] or ["· 暂无已分配的执裁场次"]
            v_lines = [
                f"· #{f['id']} {f['tournament_name']}：{f['matchup']} | {f['scheduled_at']} @ {f['court']}"
                for f in vacant
            ] or ["· 暂无可认领的空缺场次"]
            sections.append("【我的执裁与可认领场次】\n已分配执裁：\n" + "\n".join(a_lines) + "\n开放认领：\n" + "\n".join(v_lines))
        elif role in STAFF_ROLES:
            flagged = sched.get("reassignment_needed", [])
            f_lines = [
                f"· 场次 #{f['fixture_id']}（{f['tournament_name']}）：{f['matchup']} | {f['scheduled_at']} @ {f['court']}（建议前往排赛管理使用 AI 调赛建议）"
                for f in flagged
            ] or ["· 当前没有因请假待调赛的场次"]
            sections.append(
                f"【赛事管理态势概览】\n"
                f"· 已发布赛事数：{sched.get('published_tournaments', 0)} | 待发布赛程草稿：{sched.get('draft_schedule_count', 0)} 场\n"
                f"· 获批请假待调赛场次：\n" + "\n".join(f_lines)
            )

    if "leave_status" in tool_outputs:
        lines = tool_outputs["leave_status"] or ["暂无请假申请"]
        sections.append("【我的请假进度】\n" + "\n".join(lines))
    if "leave_draft" in tool_outputs:
        draft_info = tool_outputs["leave_draft"]
        if draft_info.get("eligible"):
            sections.append(
                "【请假说明文案草稿（仅草稿，未自动提交）】\n"
                f"{draft_info['draft_text']}\n"
                f"提示：{draft_info['notice']}"
            )
        else:
            sections.append(f"【请假辅助说明】\n{draft_info['message']}")

    if not sections:
        return "您好！我是校园体育赛事助手，可以为您介绍网球、羽毛球、乒乓球、匹克球、篮球单挑的规则与装备，查询可见赛事与本人赛程，或起草请假说明文案。"
    return "\n\n".join(sections)


def ask_campus_assistant(user, question, ip=None):
    """Workflow 2：权限感知的校园运动导览与赛事助手 Agent。"""
    cleaned = validate_question(question)
    _enforce_rate_limit(user, "chat", ip)

    private = bool(re.search(r"请.{0,3}假|病假|事假|请休|起草|事由|文案|体检|看病|就医|诊断|病历|leave|sick|medical", cleaned, re.I))
    blocked, rule_name = detect_prompt_injection(cleaned)
    if blocked:
        AIAssistantLog.objects.create(
            user=user,
            endpoint="chat",
            prompt_preview="已拦截的请求",
            response_text="",
            tools_used="",
            engine_mode="guardrail",
            blocked_reason="prompt_injection",
        )
        record(
            actor=user,
            action="ai_prompt_blocked",
            ip=ip,
            after=f"reason=prompt_injection rule={rule_name}",
        )
        raise PromptInjectionBlocked("检测到疑似提示词注入或越权探测指令，安全护栏已阻断本次请求并记录审计。")

    tools_used, tool_outputs = _select_tools_for_question(user, cleaned)
    answer = _synthesize_local_answer(user, tool_outputs)
    engine_mode = "local_engine"

    private = private or "leave_draft" in tools_used or "leave_status" in tools_used
    if not private and is_live_llm_configured():
        messages = [
            {
                "role": "system",
                "content": (
                    "请用简短的中文纯文本，不要输出字段名或 Markdown。平台没有提供选手名额或剩余容量，禁止推断是否已满。"
                    "待调整场次请标明状态。"
                    "你是校园体育赛事平台的只读安全助手。只能依据下方受控工具返回的数据如实作答，"
                    "严禁编造未提供的赛事/人员信息，严禁输出 HTML 或脚本标签，严禁执行越权操作。"
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "user_role": user.role,
                        "question": cleaned,
                        "tool_results": tool_outputs,
                    },
                    ensure_ascii=False,
                ),
            },
        ]
        try:
            llm_reply = call_chat_completion(messages, temperature=0.25, max_tokens=700)
        except LLMGatewayError:
            llm_reply = None
        if llm_reply and not re.search(r"剩余名额|名额.{0,6}(?:满|剩|零|0)|已满|满员|报满|剩余.{0,6}(?:人|名)", llm_reply):
            answer = llm_reply
            engine_mode = "live_llm"

    safe_answer = sanitize_output(answer)
    log = AIAssistantLog.objects.create(
        user=user,
        endpoint="chat",
        prompt_preview="请假相关咨询" if private else cleaned[:200],
        response_text="仅本次显示，未保存内容。" if private else safe_answer,
        tools_used=",".join(tools_used),
        engine_mode=engine_mode,
        blocked_reason="",
    )
    return {
        "answer": safe_answer,
        "tools_used": tools_used,
        "engine_mode": engine_mode,
        "guardrail_status": "已通过防注入、长度校验与速率限制检查",
        "scope_label": f"{user.username}（{user.get_role_display()}）",
        "log": log,
    }
