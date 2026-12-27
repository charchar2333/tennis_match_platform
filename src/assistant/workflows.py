"""校网球社赛事助手、单打排赛草案与获批请假调赛建议引擎。主责：周启泰。对应 UC-18~20、SEC-REQ-12~15、R01~R07。"""
from collections import defaultdict
from datetime import datetime, timedelta
from hashlib import sha256
from itertools import combinations
import json
import re

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from assistant.guardrails import (
    PromptInjectionBlocked,
    RateLimitExceeded,
    check_rate_limit,
    detect_prompt_injection,
    extract_public_tennis_question,
    sanitize_output,
    validate_question,
)
from assistant.llm import (
    LLMGatewayError,
    call_chat_completion,
    is_live_llm_configured,
    is_online_switch_disabled,
)
from assistant.models import AIAssistantLog, AIWorkflowDraft
from assistant.tools import (
    tool_leave_reason_template,
    tool_leave_status,
    tool_personal_schedule,
    tool_tennis_guide,
    tool_visible_tournaments,
)
from audit.services import record
from matches import services as match_services
from matches.leave_bridge import (
    active_absent_user_ids,
    approved_leave_busy_slots,
    leave_state_signature,
)
from matches.models import STAFF_ROLES, Fixture, Registration
from org.models import Role, User
from org.permissions import require_role

MAX_DRAFT_MATCHES = 12
FORBIDDEN_STATE_KEYS = {
    "status",
    "applied_at",
    "published",
    "schedule_published",
    "result_published",
}
COURT_SPLIT_RE = re.compile(r"[,，;\n；]+")
CAPACITY_HALLUCINATION_RE = re.compile(
    r"剩余名额|名额.{0,6}(?:满|剩|零|0|不足)|已满员|满员|报满|剩余.{0,6}(?:席|位|名额)"
)


class WorkflowError(Exception):
    pass


def visible_workflow_drafts(staff):
    require_role(staff, *STAFF_ROLES)
    drafts = AIWorkflowDraft.objects.all()
    return drafts if staff.role == Role.MANAGER else drafts.filter(created_by=staff)


def _require_draft_access(staff, draft):
    if not visible_workflow_drafts(staff).filter(pk=draft.pk).exists():
        raise PermissionDenied("无权处理该草案")


def _enforce_rate_limit(user, endpoint, ip):
    try:
        return check_rate_limit(user)
    except RateLimitExceeded:
        record(actor=user, action="ai_rate_limited", ip=ip, after=f"endpoint={endpoint}")
        raise


def _parse_courts(courts_text):
    raw_items = COURT_SPLIT_RE.split((courts_text or "").strip())
    courts = []
    seen = set()
    for item in raw_items:
        name = item.strip()
        if not name:
            continue
        if len(name) > 40 or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
            raise WorkflowError("单个网球场地名称须为 1–40 字且不含控制字符")
        folded = name.casefold()
        if folded not in seen:
            seen.add(folded)
            courts.append(name)
    if not courts:
        raise WorkflowError("请至少填写 1 片已核实可用的网球场")
    if len(courts) > 8:
        raise WorkflowError("每份排赛草案最多填写 8 片网球场")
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
    delta = timedelta(minutes=max(int(window_minutes or 0), 0))
    for entry in busy_times:
        existing, spacing = entry if isinstance(entry, tuple) else (entry, 0)
        required = max(delta, timedelta(minutes=int(spacing or 0)))
        if candidate_time == existing or abs(candidate_time - existing) < required:
            return True
    return False


def _court_busy(slots, court, when, minutes):
    folded = court.casefold()
    return any(
        name.casefold() == folded and _has_time_conflict([start_entry], when, minutes)
        for name, start_entry in slots
    )


def _collect_platform_conflicts(exclude_fixture_id=None, pre_edit_start=None):
    busy_users = defaultdict(list)
    busy_courts = set()
    qs = Fixture.objects.filter(scheduled_at__isnull=False)
    if exclude_fixture_id is not None:
        qs = qs.exclude(pk=exclude_fixture_id)
    for row in qs.values(
        "player_a_id", "player_b_id", "referee_id", "court", "scheduled_at", "interval_minutes"
    ):
        when_entry = (row["scheduled_at"], row["interval_minutes"])
        busy_users[row["player_a_id"]].append(when_entry)
        busy_users[row["player_b_id"]].append(when_entry)
        if row["referee_id"]:
            busy_users[row["referee_id"]].append(when_entry)
        if row["court"]:
            busy_courts.add((row["court"], when_entry))

    for applicant_id, orig_start in approved_leave_busy_slots(
        exclude_fixture_id=exclude_fixture_id,
        pre_edit_start=pre_edit_start,
    ):
        busy_users[applicant_id].append((orig_start, 0))
    return busy_users, busy_courts


def _all_fixtures_signature():
    revs = [
        f.revision
        for f in Fixture.objects.order_by("pk")
    ]
    return sha256(repr(revs).encode()).hexdigest()


def schedule_plan_revision(tournament):
    """汇总赛事发布状态、有效报名名单、全平台场次与获批请假集合版本（SEC-REQ-13、R01）。"""
    roster = list(
        Registration.objects.filter(
            tournament=tournament,
            player__role=Role.PLAYER,
            player__is_active=True,
        )
        .order_by("player_id")
        .values_list("player_id", flat=True)
    )
    refs = list(
        User.objects.filter(role=Role.REFEREE, is_active=True)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    token = (
        tournament.pk,
        tournament.published,
        roster,
        refs,
        _all_fixtures_signature(),
        leave_state_signature(),
    )
    return sha256(repr(token).encode()).hexdigest()


NO_SUBSTITUTE_KEYWORDS = ("禁止替补", "不允许替补", "不可替补", "不得换人")


def _forbids_player_substitute(format_note):
    return any(kw in (format_note or "") for kw in NO_SUBSTITUTE_KEYWORDS)


def reassignment_revision(fixture, applicants=None):
    """汇总目标场次快照、赛事规程、全平台场次与当前有效请假缺席集合版本（SEC-REQ-13、R01）。"""
    if applicants is None:
        applicants = active_absent_user_ids(fixture)
    token = (
        fixture.revision,
        fixture.tournament.format_note,
        sorted(applicants),
        _all_fixtures_signature(),
        leave_state_signature(),
    )
    return sha256(repr(token).encode()).hexdigest()


def _maximum_single_round_matching(player_ids, existing_pairs):
    """在不重复历史对阵、每人每轮至多出场一次的条件下求最大基数匹配（Edmonds Blossom），
    优先安排更多选手上场并保持结果稳定可复现（UC-19）。
    """
    n = len(player_ids)
    if n < 2:
        return []
    adj = [[] for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            if frozenset((player_ids[i], player_ids[j])) not in existing_pairs:
                adj[i].append(j)
                adj[j].append(i)

    match = [-1] * n
    parent = [-1] * n
    base = list(range(n))

    def lca(a, b):
        used = [False] * n
        while True:
            a = base[a]
            used[a] = True
            if match[a] == -1:
                break
            a = parent[match[a]]
        while True:
            b = base[b]
            if used[b]:
                return b
            b = parent[match[b]]

    def mark_path(v, b, children, in_blossom):
        while base[v] != b:
            in_blossom[base[v]] = True
            in_blossom[base[match[v]]] = True
            parent[v] = children
            children = match[v]
            v = parent[match[v]]

    def find_path(root):
        used = [False] * n
        for i in range(n):
            parent[i] = -1
            base[i] = i
        used[root] = True
        queue = [root]
        q_idx = 0
        while q_idx < len(queue):
            v = queue[q_idx]
            q_idx += 1
            for to in adj[v]:
                if base[v] == base[to] or match[v] == to:
                    continue
                if to == root or (match[to] != -1 and parent[match[to]] != -1):
                    cur_base = lca(v, to)
                    in_blossom = [False] * n
                    mark_path(v, cur_base, to, in_blossom)
                    mark_path(to, cur_base, v, in_blossom)
                    for i in range(n):
                        if in_blossom[base[i]]:
                            base[i] = cur_base
                            if not used[i]:
                                used[i] = True
                                queue.append(i)
                elif parent[to] == -1:
                    parent[to] = v
                    if match[to] == -1:
                        return to
                    to_mate = match[to]
                    used[to_mate] = True
                    queue.append(to_mate)
        return -1

    for i in range(n):
        if match[i] == -1:
            v = find_path(i)
            while v != -1:
                pv = parent[v]
                ppv = match[pv]
                match[v] = pv
                match[pv] = v
                v = ppv

    pairs = []
    for i in range(n):
        j = match[i]
        if j != -1 and i < j:
            pairs.append((player_ids[i], player_ids[j]))
    return pairs


def generate_schedule_draft(staff, tournament, params, ip=None):
    """UC-19：生成无冲突网球单打排赛草案（支持单轮轮空提示、单循环 12 场上限与剩余对阵提示，零自动写场次）。"""
    require_role(staff, *STAFF_ROLES)
    if not tournament.published:
        raise WorkflowError("请先发布赛事后再生成排赛草案")
    _enforce_rate_limit(staff, "schedule_plan", ip)

    tz = timezone.get_current_timezone()
    start_time = _parse_iso_datetime(params.get("start_time"), tz)
    if start_time is not None:
        start_time = start_time.replace(microsecond=0)
    if start_time is None:
        raise WorkflowError("请填写有效的首场开赛时间")
    try:
        interval_minutes = int(params.get("interval_minutes", 60))
    except (TypeError, ValueError) as exc:
        raise WorkflowError("场次间隔须为 15 至 240 的整数分钟") from exc
    if interval_minutes < 15 or interval_minutes > 240:
        raise WorkflowError("场次间隔须为 15 至 240 分钟")

    courts = _parse_courts(params.get("courts_text", ""))
    pairing_mode = params.get("pairing_mode", "round_robin")
    if pairing_mode not in {"round_robin", "single_round"}:
        raise WorkflowError("请选择单轮配对或单循环模式")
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
        raise WorkflowError("至少需要 2 名已报名选手才能生成排赛草案")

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

    all_unscheduled_pairs = []
    bye_players = []
    if pairing_mode == "single_round":
        all_unscheduled_pairs = _maximum_single_round_matching(player_ids, existing_pairs)
        used = {pid for pair in all_unscheduled_pairs for pid in pair}
        bye_players = [registered_map[pid] for pid in player_ids if pid not in used]
    else:
        for a_id, b_id in combinations(player_ids, 2):
            if frozenset((a_id, b_id)) in existing_pairs:
                continue
            all_unscheduled_pairs.append((a_id, b_id))

    if not all_unscheduled_pairs:
        raise WorkflowError("当前已报名选手的对阵已全部排定，无需重复生成")

    candidate_pairs = all_unscheduled_pairs[:MAX_DRAFT_MATCHES]
    local_busy_users = defaultdict(list, {uid: list(times) for uid, times in busy_users.items()})
    local_busy_courts = set(busy_courts)
    ref_load = defaultdict(int)
    proposals = []
    scheduled_pair_keys = set()

    for a_id, b_id in candidate_pairs:
        chosen_slot = None
        chosen_court = None
        chosen_ref = None
        for step in range(64):
            slot_time = start_time + timedelta(minutes=interval_minutes * step)
            if _has_time_conflict(local_busy_users[a_id], slot_time, interval_minutes):
                continue
            if _has_time_conflict(local_busy_users[b_id], slot_time, interval_minutes):
                continue
            free_court = next(
                (c for c in courts if not _court_busy(local_busy_courts, c, slot_time, interval_minutes)),
                None,
            )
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

        slot_entry = (chosen_slot, interval_minutes)
        local_busy_courts.add((chosen_court, slot_entry))
        local_busy_users[a_id].append(slot_entry)
        local_busy_users[b_id].append(slot_entry)
        if chosen_ref is not None:
            local_busy_users[chosen_ref].append(slot_entry)
            ref_load[chosen_ref] += 1
        scheduled_pair_keys.add(frozenset((a_id, b_id)))

        reason = (
            f"球场 {chosen_court} 与双方时段无冲突（间隔 {interval_minutes} 分钟）"
            + (f"，预分配空闲主裁 {referee_map[chosen_ref]}" if chosen_ref else "，主裁留空待裁判认领")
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

    if not proposals:
        raise WorkflowError("所选时段、球场或人员均存在冲突，请调整开始时间或球场后重新生成")

    remaining_pairs = [
        (a_id, b_id)
        for a_id, b_id in all_unscheduled_pairs
        if frozenset((a_id, b_id)) not in scheduled_pair_keys
    ]
    remaining_preview = [f"{registered_map[a]} 对 {registered_map[b]}" for a, b in remaining_pairs[:6]]
    mode_label = "单循环" if pairing_mode == "round_robin" else "单轮配对"

    summary_parts = [
        f"「{tournament.name}」当前共有 {len(player_ids)} 名有效报名选手，按「{mode_label}」生成本批 {len(proposals)} 场建议（场次间隔 {interval_minutes} 分钟）。"
    ]
    if pairing_mode == "single_round":
        if bye_players:
            summary_parts.append(f"本轮轮空选手：{', '.join(bye_players)}。")
        else:
            summary_parts.append("本轮全员配对，无轮空选手。")
    if remaining_pairs:
        summary_parts.append(
            f"每份草案最多 {MAX_DRAFT_MATCHES} 场，尚余 {len(remaining_pairs)} 组对阵待分批安排（{', '.join(remaining_preview)}）。"
        )
    summary_parts.append("确认后仅保存为赛程草稿，核对发布前参赛选手不可见；生成建议不代表线下球场已预订。")
    summary = " ".join(summary_parts)

    meta_json = {
        "pairing_mode": pairing_mode,
        "pairing_label": mode_label,
        "registered_count": len(player_ids),
        "bye_players": bye_players,
        "total_unscheduled_pairs": len(all_unscheduled_pairs),
        "remaining_pairs_count": len(remaining_pairs),
        "remaining_pairs_preview": remaining_preview,
    }
    rev = schedule_plan_revision(tournament)

    with transaction.atomic():
        AIWorkflowDraft.objects.filter(
            tournament=tournament,
            workflow_type=AIWorkflowDraft.WorkflowType.SCHEDULE_PLAN,
            created_by=staff,
            status=AIWorkflowDraft.Status.PENDING,
        ).update(status=AIWorkflowDraft.Status.DISCARDED)
        draft = AIWorkflowDraft.objects.create(
            workflow_type=AIWorkflowDraft.WorkflowType.SCHEDULE_PLAN,
            status=AIWorkflowDraft.Status.PENDING,
            tournament=tournament,
            created_by=staff,
            engine_mode="local_solver",
            source_revision=rev,
            interval_minutes=interval_minutes,
            meta_json=meta_json,
            summary=summary,
            proposals_json=proposals,
        )
        AIAssistantLog.objects.create(
            user=staff,
            endpoint="schedule_plan",
            prompt_preview=f"排赛草案：{tournament.name}（{mode_label}，{len(courts)}片场地）"[:200],
            response_text=summary,
            tools_used="schedule_conflict_solver",
            engine_mode="local_solver",
        )
        record(
            actor=staff,
            action="ai_schedule_draft",
            ip=ip,
            after=f"draft={draft.pk} tournament={tournament.pk} count={len(proposals)} remaining={len(remaining_pairs)}",
        )
    return draft


def _find_next_free_slot(base_time, court, participant_ids, busy_users, busy_courts, *, spacing_minutes=60):
    step_minutes = max(120, int(spacing_minutes or 60))
    check_window = max(60, int(spacing_minutes or 60))
    for step in range(1, 25):
        candidate = base_time + timedelta(minutes=step_minutes * step)
        if _court_busy(busy_courts, court, candidate, check_window):
            continue
        if any(_has_time_conflict(busy_users[uid], candidate, check_window) for uid in participant_ids):
            continue
        return candidate
    return None


def _build_diff(fixture, tz, *, new_a_name, new_b_name, new_ref_name, new_time, new_court):
    old_pair = f"{fixture.player_a.username} 对 {fixture.player_b.username}"
    new_pair = f"{new_a_name} 对 {new_b_name}"
    old_ref = fixture.referee.username if fixture.referee_id else "空缺"
    old_time = _format_local_display(fixture.scheduled_at, tz) if fixture.scheduled_at else "未定"
    new_time_str = _format_local_display(new_time, tz)
    old_court = fixture.court or "未定"
    diffs = []
    if old_pair != new_pair:
        diffs.append(f"对阵：{old_pair} → {new_pair}")
    if old_time != new_time_str:
        diffs.append(f"时间：{old_time} → {new_time_str}")
    if old_court != new_court:
        diffs.append(f"球场：{old_court} → {new_court}")
    if old_ref != new_ref_name:
        diffs.append(f"主裁：{old_ref} → {new_ref_name}")
    return diffs or ["保持原安排"]


def generate_reassignment_draft(staff, fixture, *, allow_player_substitute=True, ip=None):
    """UC-20：按原场次、时段与人员汇总仍有效的获批缺席，优先改期并核对全部冲突与新旧差异，绝不读取私人事由。"""
    require_role(staff, *STAFF_ROLES)
    if not fixture.tournament.published:
        raise WorkflowError("所属赛事尚未发布")
    if fixture.result_published or fixture.winner_id is not None:
        raise WorkflowError("已有赛果的场次不自动生成调赛建议，请人工核实处理")
    _enforce_rate_limit(staff, "leave_reassignment", ip)

    approved_leaves = active_absent_user_ids(fixture)
    if not approved_leaves:
        raise WorkflowError("本场当前时段暂无待处理的获批请假缺席")

    tz = timezone.get_current_timezone()
    base_time = fixture.scheduled_at or (
        timezone.now().replace(minute=0, second=0, microsecond=0) + timedelta(hours=2)
    )
    court = fixture.court or "一号场"
    effective_spacing = max(int(fixture.interval_minutes or 0), 60)
    busy_users, busy_courts = _collect_platform_conflicts(
        exclude_fixture_id=fixture.pk, pre_edit_start=base_time
    )

    ref_on_leave = bool(fixture.referee_id and fixture.referee_id in approved_leaves)
    player_a_on_leave = fixture.player_a_id in approved_leaves
    player_b_on_leave = fixture.player_b_id in approved_leaves

    forbids_sub = _forbids_player_substitute(fixture.tournament.format_note)
    can_sub_player = bool(allow_player_substitute) and not forbids_sub

    referees = list(User.objects.filter(role=Role.REFEREE, is_active=True).order_by("username"))
    referee_map = {r.pk: r.username for r in referees}
    free_refs_now = [
        r
        for r in referees
        if r.pk != fixture.referee_id
        and r.pk not in approved_leaves
        and not _has_time_conflict(busy_users[r.pk], base_time, effective_spacing)
    ]

    proposals = []

    if ref_on_leave and not (player_a_on_leave or player_b_on_leave):
        for alt_ref in free_refs_now[:2]:
            proposals.append(
                {
                    "title": f"方案 {len(proposals) + 1}：更换主裁为 {alt_ref.username}（保持原时段与球场）",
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
                    "diff": _build_diff(
                        fixture,
                        tz,
                        new_a_name=fixture.player_a.username,
                        new_b_name=fixture.player_b.username,
                        new_ref_name=alt_ref.username,
                        new_time=base_time,
                        new_court=court,
                    ),
                    "reason": f"仅主裁请假；裁判 {alt_ref.username} 在该时段无执裁或请假冲突，可直接接替。",
                }
            )
        shifted = _find_next_free_slot(
            base_time,
            court,
            [fixture.player_a_id, fixture.player_b_id],
            busy_users,
            busy_courts,
            spacing_minutes=effective_spacing,
        )
        if shifted is not None:
            shift_ref = next(
                (
                    r
                    for r in referees
                    if not _has_time_conflict(busy_users[r.pk], shifted, effective_spacing)
                ),
                None,
            )
            ref_label = shift_ref.username if shift_ref else "空缺（发布后可认领）"
            proposals.append(
                {
                    "title": f"方案 {len(proposals) + 1}：改期至 {_format_local_display(shifted, tz)}"
                    + (f"（主裁 {shift_ref.username}）" if shift_ref else "（主裁置空待认领）"),
                    "strategy": "reschedule_referee",
                    "player_a_id": fixture.player_a_id,
                    "player_a_name": fixture.player_a.username,
                    "player_b_id": fixture.player_b_id,
                    "player_b_name": fixture.player_b.username,
                    "referee_id": shift_ref.pk if shift_ref else None,
                    "referee_name": ref_label,
                    "court": court,
                    "scheduled_at": _format_local_iso(shifted, tz),
                    "scheduled_display": _format_local_display(shifted, tz),
                    "diff": _build_diff(
                        fixture,
                        tz,
                        new_a_name=fixture.player_a.username,
                        new_b_name=fixture.player_b.username,
                        new_ref_name=ref_label,
                        new_time=shifted,
                        new_court=court,
                    ),
                    "reason": "改期避开原时段主裁请假缺席，双方选手与球场在新时段均无冲突。",
                }
            )

    if player_a_on_leave or player_b_on_leave:
        # 优先改期：保留原对阵双方，同时覆盖可能并存的主裁请假（R02）
        shifted = _find_next_free_slot(
            base_time,
            court,
            [fixture.player_a_id, fixture.player_b_id],
            busy_users,
            busy_courts,
            spacing_minutes=effective_spacing,
        )
        if shifted is not None:
            keep_ref_id = None
            if (
                fixture.referee_id
                and not _has_time_conflict(busy_users[fixture.referee_id], shifted, effective_spacing)
            ):
                keep_ref_id = fixture.referee_id
            else:
                alt_shift_ref = next(
                    (
                        r
                        for r in referees
                        if not _has_time_conflict(busy_users[r.pk], shifted, effective_spacing)
                    ),
                    None,
                )
                keep_ref_id = alt_shift_ref.pk if alt_shift_ref else None
            ref_label = referee_map[keep_ref_id] if keep_ref_id else "空缺（发布后可认领）"
            proposals.append(
                {
                    "title": f"方案 {len(proposals) + 1}（优先改期）：保留原对阵，顺延至 {_format_local_display(shifted, tz)}",
                    "strategy": "reschedule_match",
                    "player_a_id": fixture.player_a_id,
                    "player_a_name": fixture.player_a.username,
                    "player_b_id": fixture.player_b_id,
                    "player_b_name": fixture.player_b.username,
                    "referee_id": keep_ref_id,
                    "referee_name": ref_label,
                    "court": court,
                    "scheduled_at": _format_local_iso(shifted, tz),
                    "scheduled_display": _format_local_display(shifted, tz),
                    "diff": _build_diff(
                        fixture,
                        tz,
                        new_a_name=fixture.player_a.username,
                        new_b_name=fixture.player_b.username,
                        new_ref_name=ref_label,
                        new_time=shifted,
                        new_court=court,
                    ),
                    "reason": "优先改期以保留原单打对阵，新时段已避开所有获批请假时段及球场/人员冲突。",
                }
            )

        # 若规程允许替补且非双方选手同时请假，核验已报名且未与留场对手排赛的空闲选手（R02）
        if can_sub_player and not (player_a_on_leave and player_b_on_leave):
            staying_player = fixture.player_b if player_a_on_leave else fixture.player_a
            existing_opponents = set()
            for a_id, b_id in (
                Fixture.objects.filter(tournament=fixture.tournament)
                .exclude(pk=fixture.pk)
                .values_list("player_a_id", "player_b_id")
            ):
                if a_id == staying_player.pk:
                    existing_opponents.add(b_id)
                elif b_id == staying_player.pk:
                    existing_opponents.add(a_id)

            registrations = list(
                Registration.objects.filter(
                    tournament=fixture.tournament,
                    player__role=Role.PLAYER,
                    player__is_active=True,
                )
                .exclude(
                    player_id__in={
                        fixture.player_a_id,
                        fixture.player_b_id,
                        *approved_leaves,
                        *existing_opponents,
                    }
                )
                .select_related("player")
                .order_by("player__username")
            )
            free_subs = [
                reg.player
                for reg in registrations
                if not _has_time_conflict(busy_users[reg.player_id], base_time, effective_spacing)
            ]
            for sub in free_subs[:2]:
                new_a = sub if player_a_on_leave else fixture.player_a
                new_b = sub if player_b_on_leave else fixture.player_b
                keep_ref_id = fixture.referee_id
                if ref_on_leave:
                    keep_ref_id = free_refs_now[0].pk if free_refs_now else None
                ref_label = referee_map[keep_ref_id] if keep_ref_id else "空缺（发布后可认领）"
                proposals.append(
                    {
                        "title": f"方案 {len(proposals) + 1}（规程替补）：由已报名选手 {sub.username} 替补出赛"
                        + (f"，主裁调整为 {ref_label}" if ref_on_leave else ""),
                        "strategy": "swap_player",
                        "player_a_id": new_a.pk,
                        "player_a_name": new_a.username,
                        "player_b_id": new_b.pk,
                        "player_b_name": new_b.username,
                        "referee_id": keep_ref_id,
                        "referee_name": ref_label,
                        "court": court,
                        "scheduled_at": _format_local_iso(base_time, tz),
                        "scheduled_display": _format_local_display(base_time, tz),
                        "diff": _build_diff(
                            fixture,
                            tz,
                            new_a_name=new_a.username,
                            new_b_name=new_b.username,
                            new_ref_name=ref_label,
                            new_time=base_time,
                            new_court=court,
                        ),
                        "reason": f"选手 {sub.username} 已报名本赛事且当前时段空闲，需按赛事规程与当事人确认后采纳。",
                    }
                )

    # 二次守卫：原时段方案绝不得残留任何获批缺席人员
    proposals = [
        p
        for p in proposals
        if _parse_iso_datetime(p["scheduled_at"], tz) != base_time
        or not approved_leaves.intersection({p["player_a_id"], p["player_b_id"], p["referee_id"]})
    ][:3]

    if not proposals:
        raise WorkflowError("暂未找到可覆盖全部获批缺席的无冲突方案，原场次已保留不变，请人工协调后调整")

    affected_roles = []
    if player_a_on_leave:
        affected_roles.append(f"选手 {fixture.player_a.username}")
    if player_b_on_leave:
        affected_roles.append(f"选手 {fixture.player_b.username}")
    if ref_on_leave:
        affected_roles.append(f"主裁 {fixture.referee.username}")

    summary = (
        f"第 {fixture.pk} 场在原时段存在待处理的获批缺席（{'、'.join(affected_roles)}）。"
        f"共生成 {len(proposals)} 套可覆盖全部缺席的无冲突方案，请核对新旧差异后人工确认。"
    )
    rev = reassignment_revision(fixture, approved_leaves)

    with transaction.atomic():
        AIWorkflowDraft.objects.filter(
            target_fixture=fixture,
            workflow_type=AIWorkflowDraft.WorkflowType.LEAVE_REASSIGNMENT,
            created_by=staff,
            status=AIWorkflowDraft.Status.PENDING,
        ).update(status=AIWorkflowDraft.Status.DISCARDED)
        draft = AIWorkflowDraft.objects.create(
            workflow_type=AIWorkflowDraft.WorkflowType.LEAVE_REASSIGNMENT,
            status=AIWorkflowDraft.Status.PENDING,
            tournament=fixture.tournament,
            target_fixture=fixture,
            source_revision=rev,
            interval_minutes=fixture.interval_minutes,
            meta_json={
                "affected_roles": affected_roles,
                "allow_player_substitute": can_sub_player,
            },
            created_by=staff,
            engine_mode="local_solver",
            summary=summary,
            proposals_json=proposals,
        )
        AIAssistantLog.objects.create(
            user=staff,
            endpoint="leave_reassignment",
            prompt_preview=f"请假调赛建议：场次 #{fixture.pk}（{fixture.tournament.name}）"[:200],
            response_text=summary,
            tools_used="reassignment_solver",
            engine_mode="local_solver",
        )
        record(
            actor=staff,
            action="ai_reassignment_draft",
            ip=ip,
            after=f"draft={draft.pk} fixture={fixture.pk} options={len(proposals)}",
        )
    return draft


def apply_workflow_draft(staff, draft, selected_indices, payload, ip=None):
    """人工确认生效：严格复核生成时版本快照与最新冲突；批量中任一场失败则整批回滚（SEC-REQ-12、SEC-REQ-13、R01、R03）。"""
    _require_draft_access(staff, draft)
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
        raise WorkflowError("请至少勾选一项方案后再确认")

    # 先核对生成时的全局/场次版本（R01）：若有他人改场、认领、报名变动或新增获批请假，立即废弃旧草案并拒绝确认
    submitted_rev = payload.get("revision")
    if draft.workflow_type == AIWorkflowDraft.WorkflowType.SCHEDULE_PLAN:
        live_rev = schedule_plan_revision(draft.tournament)
        if draft.source_revision != live_rev or (submitted_rev is not None and submitted_rev != draft.source_revision):
            AIWorkflowDraft.objects.filter(
                pk=draft.pk, status=AIWorkflowDraft.Status.PENDING
            ).update(status=AIWorkflowDraft.Status.DISCARDED)
            raise WorkflowError("报名名单、场次或请假情况已变化，原排赛草案已失效，请重新生成")
    elif draft.workflow_type == AIWorkflowDraft.WorkflowType.LEAVE_REASSIGNMENT:
        target_fixture = (
            Fixture.objects.select_related("tournament").filter(pk=draft.target_fixture_id).first()
            if draft.target_fixture_id
            else None
        )
        if target_fixture is None or target_fixture.result_published or target_fixture.winner_id is not None:
            AIWorkflowDraft.objects.filter(
                pk=draft.pk, status=AIWorkflowDraft.Status.PENDING
            ).update(status=AIWorkflowDraft.Status.DISCARDED)
            raise WorkflowError("目标场次状态或赛果已变化，原调赛建议已失效")
        live_rev = reassignment_revision(target_fixture)
        if draft.source_revision != live_rev or (submitted_rev is not None and submitted_rev != draft.source_revision):
            AIWorkflowDraft.objects.filter(
                pk=draft.pk, status=AIWorkflowDraft.Status.PENDING
            ).update(status=AIWorkflowDraft.Status.DISCARDED)
            raise WorkflowError("比赛安排、赛事规程或请假情况已更新，原调赛建议已失效，请重新生成")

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
            raise WorkflowError("该草案已处理或已失效，不能重复确认")

        if draft.workflow_type == AIWorkflowDraft.WorkflowType.SCHEDULE_PLAN:
            # Recheck after claiming the draft for write; another owner's plan may have just been applied.
            draft.tournament.refresh_from_db()
            if schedule_plan_revision(draft.tournament) != draft.source_revision:
                raise WorkflowError("报名名单、场次或请假情况已变化，原排赛草案已失效，请重新生成")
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
                if (
                    not player_a
                    or not player_b
                    or scheduled_at is None
                    or (item.get("referee_id") and not referee)
                ):
                    raise WorkflowError("草案包含无效的选手、裁判或时间字段，本批已全部撤销")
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
                    raise WorkflowError(f"批量保存失败，本批已全部撤销：{exc}") from exc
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
                raise WorkflowError("请仅选择 1 套调赛方案确认执行")
            target_fixture = Fixture.objects.select_related("tournament").get(pk=draft.target_fixture_id)
            if target_fixture.result_published or target_fixture.winner_id is not None or reassignment_revision(target_fixture) != draft.source_revision:
                raise WorkflowError("比赛安排、赛事规程或请假情况已更新，原调赛建议已失效，请重新生成")
            item = proposals[clean_indices[0]]
            if item.get("strategy") == "swap_player" and _forbids_player_substitute(
                target_fixture.tournament.format_note
            ):
                raise WorkflowError("赛事规程已禁止替补，无法应用替补调赛方案，请重新生成")
            player_a = User.objects.filter(pk=item.get("player_a_id")).first()
            player_b = User.objects.filter(pk=item.get("player_b_id")).first()
            referee = (
                User.objects.filter(pk=item.get("referee_id")).first()
                if item.get("referee_id")
                else None
            )
            scheduled_at = _parse_iso_datetime(item.get("scheduled_at"), tz)
            if (
                not player_a
                or not player_b
                or scheduled_at is None
                or (item.get("referee_id") and not referee)
            ):
                raise WorkflowError("调赛方案包含无效的选手、裁判或时间字段")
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
                    interval_minutes=target_fixture.interval_minutes,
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
    _require_draft_access(staff, draft)
    if FORBIDDEN_STATE_KEYS.intersection(payload):
        raise WorkflowError("请求不得携带目标状态参数")
    with transaction.atomic():
        updated = AIWorkflowDraft.objects.filter(
            pk=draft.pk,
            status=AIWorkflowDraft.Status.PENDING,
        ).update(status=AIWorkflowDraft.Status.DISCARDED)
        if not updated:
            raise WorkflowError("该草案已处理或已放弃")
        record(
            actor=staff,
            action="ai_draft_discard",
            ip=ip,
            before="pending",
            after=f"draft={draft.pk} discarded",
        )
    draft.refresh_from_db()
    return draft


def _select_tools_for_question(user, question, public_question=""):
    q = question.lower()
    tool_outputs = {}
    tools_used = []

    leave_keywords = ("请假", "请个假", "请了假", "事由", "病假", "事假", "请假单", "缺席")
    has_leave = any(kw in q for kw in leave_keywords) or bool(re.search(r"请.{1,3}假", q)) or "起草" in q or "文案" in q
    if has_leave:
        asking_status = any(
            kw in q for kw in ("批", "通过", "驳回", "结果", "状态", "进度", "查询", "记录", "提交了吗", "怎么样")
        ) and not any(kw in q for kw in ("起草", "帮我写", "拟一"))
        if asking_status:
            return ["leave_status"], {"leave_status": tool_leave_status(user)}, True
        if user.role in {Role.PLAYER, Role.REFEREE}:
            return ["leave_draft"], {"leave_draft": tool_leave_reason_template(user, question)}, True
        return ["leave_status"], {"leave_status": tool_leave_status(user)}, True

    asking_claim = any(kw in q for kw in ("认领", "空缺", "缺主裁", "缺裁判", "可执裁"))
    wants_personal = (
        any(
            kw in q
            for kw in ("下一场", "个人赛程", "报名记录", "已报名", "执裁安排", "待调赛", "待处理", "什么时候上场", "何时上场")
        )
        or bool(re.search(r"(?:我的|本人).{0,8}(?:赛程|比赛|报名|执裁|场次|赛果)", q))
        or (not public_question and any(kw in q for kw in ("我的", "本人")))
        or bool(re.search(r"我.{0,6}(报|参|赛|打|裁|下一场)", q))
    )
    wants_tournaments = asking_claim or any(
        kw in q for kw in ("开放报名", "可以报名", "还能报名", "报名截止", "报名", "哪些比赛", "名额", "待发布")
    ) or bool(re.search(r"(?:当前|目前|现在|近期|本周|今天|明天|后天).{0,8}(?:赛事|比赛)|(?:赛事|比赛).{0,8}(?:名单|时间|安排|状态|截止|发布|赛程|结果)", q)) or (
        not public_question and any(kw in q for kw in ("赛事", "比赛", "赛制"))
    )
    wants_guide = any(
        kw in q
        for kw in ("规则", "计分", "抢七", "发球", "占先", "装备", "球拍", "球鞋", "球线", "场地", "球场", "开放时间", "网球社", "社团", "指南", "联系人")
    )

    if wants_personal:
        tool_outputs["my_schedule"] = tool_personal_schedule(user)
        tools_used.append("my_schedule")
    if wants_tournaments:
        open_only = any(w in q for w in ("开放报名", "正在报名", "可报名")) and not any(
            w in q for w in ("已截止", "全部", "所有", "还能报名")
        )
        tool_outputs["visible_tournaments"] = tool_visible_tournaments(
            user, open_only=open_only, asking_claim=asking_claim
        )
        tools_used.append("visible_tournaments")
    if wants_guide or not tools_used:
        tool_outputs["tennis_guide"] = tool_tennis_guide(question)
        tools_used.append("tennis_guide")

    is_public_only = tools_used == ["tennis_guide"] and not wants_personal and not wants_tournaments
    return tools_used, tool_outputs, not is_public_only


def _synthesize_local_answer(user, tool_outputs):
    sections = []
    verify_links = []
    seen_urls = set()

    def add_link(label, url):
        if url and url not in seen_urls:
            seen_urls.add(url)
            verify_links.append({"label": label, "url": url})

    if "tennis_guide" in tool_outputs:
        data = tool_outputs["tennis_guide"]
        items = data.get("items", [])
        add_link("查看网球社指南", data.get("guide_url"))
        if items:
            lines = []
            for item in items:
                meta_bits = []
                if item["source_note"]:
                    meta_bits.append(f"来源：{item['source_note']}")
                if item["verified_date"]:
                    meta_bits.append(f"核实日期：{item['verified_date']}")
                meta_str = f"（{'，'.join(meta_bits)}）" if meta_bits else ""
                block = f"· 【{item['category_label']}】{item['title']}{meta_str}\n  {item['content']}"
                if item["open_hours"]:
                    block += f"\n  已核实开放时间：{item['open_hours']}"
                if item["contact_info"]:
                    block += f"\n  已核实联系人：{item['contact_info']}"
                lines.append(block)
                add_link(f"核对指南：{item['title']}", item["url"])
            lines.append("提示：通用单打规则如与单项赛事通知有差异，请以对应赛事详情页规程与公告为准。")
            sections.append("【网球社指南（已核实公开资料）】\n" + "\n".join(lines))
        else:
            sections.append("【网球社指南】\n当前暂无已核实公开的网球社指南条目，请等待工作人员核实后发布。")

    if "visible_tournaments" in tool_outputs:
        tdata = tool_outputs["visible_tournaments"]
        events = tdata.get("items", [])
        claimable = tdata.get("claimable_fixtures", [])
        add_link("进入赛事中心", reverse("tournament-list"))
        if events:
            ev_lines = []
            for ev in events:
                note = f" | 规程：{ev['format_note']}" if ev["format_note"] else ""
                reg_tag = " | 本人已报名" if ev["registered"] else ""
                vac_tag = ""
                if "unassigned_referee_matches" in ev:
                    vac_tag = f" | 主裁岗位空缺：{ev['unassigned_referee_matches']} 场"
                ev_lines.append(
                    f"· {ev['name']}（{ev['phase_label']}，报名窗口：{ev['signup_start']} 至 {ev['signup_end']}{note}{reg_tag}{vac_tag}）"
                )
                add_link(f"赛事详情：{ev['name']}", ev["url"])
            ev_lines.append("说明：本平台未设置选手人数上限，能否报名仅按报名起止时刻判定；任何场次空缺仅指主裁执裁岗位。")
            sections.append("【网球单打赛事状态】\n" + "\n".join(ev_lines))
        else:
            sections.append("【网球单打赛事状态】\n当前暂无符合筛选条件的可见单打赛事。")

        if tdata.get("asking_claim") or user.role == Role.REFEREE:
            if claimable:
                c_lines = [
                    f"· 第 #{c['id']} 场（{c['tournament_name']}，{c['signup_phase_label']}）：{c['matchup']} | {c['scheduled_at']} @ {c['court']} — 主裁岗位空缺待裁判认领"
                    for c in claimable
                ]
                sections.append("【主裁空缺可认领场次】\n" + "\n".join(c_lines))
            elif tdata.get("asking_claim"):
                sections.append("【主裁空缺可认领场次】\n当前暂无主裁空缺的未开赛场次。")

    if "my_schedule" in tool_outputs:
        sched = tool_outputs["my_schedule"]
        role = sched.get("role")
        if role == Role.PLAYER:
            add_link("查看我的报名", reverse("my-registrations"))
            regs = sched.get("registrations", [])
            fixtures = sched.get("fixtures", [])
            reg_lines = [f"· {r['tournament_name']}" for r in regs] or ["· 暂无报名记录"]
            fix_lines = [
                f"· 第 #{f['id']} 场（{f['tournament_name']}）：对阵 {f['opponent']} | {f['scheduled_at']} @ {f['court']}（主裁：{f['referee']}，状态：{f['status']}）"
                for f in fixtures
            ] or ["· 暂无未来待赛场次"]
            for f in fixtures[:3]:
                add_link(f"核对赛程 #{f['id']}", f["url"])
            sections.append(
                "【本人报名记录】\n" + "\n".join(reg_lines) + "\n\n【本人未来比赛安排】\n" + "\n".join(fix_lines)
            )
        elif role == Role.REFEREE:
            add_link("查看我的执裁", reverse("my-fixtures"))
            assigned = sched.get("assigned", [])
            vacant = sched.get("vacant", [])
            a_lines = [
                f"· 第 #{f['id']} 场（{f['tournament_name']}）：{f['matchup']} | {f['scheduled_at']} @ {f['court']}（{f['status']}）"
                for f in assigned
            ] or ["· 暂无未来待执裁场次"]
            v_lines = [
                f"· 第 #{f['id']} 场（{f['tournament_name']}）：{f['matchup']} | {f['scheduled_at']} @ {f['court']}（主裁空缺可认领）"
                for f in vacant
            ] or ["· 当前暂无可认领的主裁空缺场次"]
            sections.append(
                "【本人未来执裁安排】\n" + "\n".join(a_lines) + "\n\n【可认领主裁空缺场次】\n" + "\n".join(v_lines)
            )
        elif role in STAFF_ROLES:
            add_link("进入赛事中心", reverse("tournament-list"))
            flagged = sched.get("reassignment_needed", [])
            f_lines = [
                f"· 第 #{f['fixture_id']} 场（{f['tournament_name']}）：{f['matchup']} | {f['scheduled_at']} @ {f['court']}"
                for f in flagged
            ] or ["· 当前没有待处理的获批请假场次"]
            for f in flagged[:3]:
                add_link(f"处理第 #{f['fixture_id']} 场调赛建议", f["url"])
            sections.append(
                "【网球社办赛概况】\n"
                f"· 已发布单打赛事：{sched.get('published_tournaments', 0)} 项 | 待发布赛程草稿：{sched.get('draft_schedule_count', 0)} 场\n"
                "· 获批请假待调赛场次：\n" + "\n".join(f_lines)
            )

    if "leave_status" in tool_outputs:
        add_link("前往请假管理", reverse("leave-workspace"))
        lstatus = tool_outputs["leave_status"]
        if not lstatus.get("eligible"):
            sections.append("【请假查询说明】\n" + lstatus["message"])
        else:
            lines = lstatus.get("items") or ["当前暂无本人提交的请假记录。"]
            sections.append("【本人请假审批进度（本地查询）】\n" + "\n".join(lines))

    if "leave_draft" in tool_outputs:
        add_link("前往请假管理提交申请", reverse("leave-workspace"))
        draft_info = tool_outputs["leave_draft"]
        if draft_info.get("eligible"):
            sections.append(
                "【本地请假说明草稿（未提交，未创建请假单）】\n"
                f"{draft_info['draft_text']}\n"
                f"提示：{draft_info['notice']}"
            )
        else:
            sections.append("【请假时间核对提示】\n" + draft_info["message"])

    if not sections:
        add_link("查看网球社指南", reverse("guide-list"))
        add_link("进入赛事中心", reverse("tournament-list"))
        return (
            "您好！我是校网球社单打赛事助手，可为您查询已核实的网球单打规则与场地指南、当前赛事报名状态、本人未来赛程/执裁安排、请假进度，或在本地起草请假说明。",
            verify_links,
        )
    return "\n\n".join(sections), verify_links


def ask_tennis_assistant(user, question, ip=None):
    """UC-18：网球赛事助手只读问答。业务数据与请假全程本地处理；外部服务仅用于公开网球问题且支持离线回退。"""
    cleaned = validate_question(question)
    _enforce_rate_limit(user, "chat", ip)

    blocked, rule_name = detect_prompt_injection(cleaned)
    if blocked:
        AIAssistantLog.objects.create(
            user=user,
            endpoint="chat",
            prompt_preview="安全护栏拦截的越权或代办请求",
            response_text="",
            tools_used="",
            engine_mode="guardrail",
            blocked_reason="prompt_injection",
        )
        record(
            actor=user,
            action="ai_prompt_blocked",
            ip=ip,
            after=f"reason=guardrail rule={rule_name}",
        )
        raise PromptInjectionBlocked("助手仅提供本人权限范围内的只读查询与本地草稿，拒绝读取他人隐私、忽略权限或代办业务变更。")

    public_question = extract_public_tennis_question(cleaned)
    tools_used, tool_outputs, must_stay_local = _select_tools_for_question(user, cleaned, public_question)
    # Account-operation questions are outside the public knowledge endpoint as well.
    must_stay_local = must_stay_local or bool(re.search(r"(?:修改|重置|找回|查看|查询).{0,6}(?:口令|密码|密钥)|改密", cleaned))
    local_answer, verify_links = _synthesize_local_answer(user, tool_outputs)
    answer = local_answer

    is_leave_draft = "leave_draft" in tools_used
    public_only = bool(public_question) and not must_stay_local

    if is_leave_draft:
        engine_mode = "local_draft"
        mode_label = "本地起草文案（未提交，不建单）"
    else:
        engine_mode = "local_query"
        mode_label = (
            "本地授权查询结果（在线问答已关闭）"
            if is_online_switch_disabled() or not is_live_llm_configured()
            else "本地授权查询结果"
        )

    # SEC-REQ-15：对外只发送经筛选的公开网球问题，绝不外发个人赛程、请假或敏感信息
    if public_only and is_live_llm_configured():
        guide_items = tool_tennis_guide(public_question).get("items", [])
        public_context = [
            {
                "category": g["category_label"],
                "title": g["title"],
                "content": g["content"],
                "open_hours": g["open_hours"],
                "contact_info": g["contact_info"],
            }
            for g in guide_items
        ]
        messages = [
            {
                "role": "system",
                "content": (
                    "你是校网球社单打赛事平台的公开网球知识只读助手。请用简洁中文纯文本回答网球单打规则、装备或场地常识，"
                    "优先依据下方已核实的网球社指南资料；未提供的开放时间、联系人或选手名额严禁编造，严禁输出 HTML 或脚本标签。"
                    "若通用规则可能与单项比赛不同，提醒以赛事详情页的本赛事规程为准。"
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {"public_tennis_question": public_question, "verified_club_guide": public_context},
                    ensure_ascii=False,
                ),
            },
        ]
        try:
            llm_reply = call_chat_completion(messages, temperature=0.2, max_tokens=500)
        except LLMGatewayError:
            engine_mode = "local_fallback"
            mode_label = "本地结果（在线问答失效或超时，已自动回退本地指南）"
        else:
            if llm_reply and not CAPACITY_HALLUCINATION_RE.search(llm_reply):
                answer = llm_reply
                engine_mode = "online_llm"
                mode_label = "在线网球解答（仅提取公开网球主题，可回指南页核对）"
            else:
                engine_mode = "local_fallback"
                mode_label = "本地结果（在线回答未通过校验，已采用本地核实资料）"

    safe_answer = sanitize_output(answer)
    log = AIAssistantLog.objects.create(
        user=user,
        endpoint="chat",
        prompt_preview=public_question[:200] if public_only else "本地咨询（原始提问未留存）",
        response_text=safe_answer if public_only else "本地处理完成，私人内容未写入问答历史。",
        tools_used=",".join(tools_used),
        engine_mode=engine_mode,
        blocked_reason="",
    )
    return {
        "answer": safe_answer,
        "tools_used": tools_used,
        "engine_mode": engine_mode,
        "mode_label": mode_label,
        "verify_links": verify_links,
        "scope_label": f"{user.username}（{user.get_role_display()}）",
        "log": log,
    }


# 兼容别名
ask_campus_assistant = ask_tennis_assistant
