"""强制绑定服务端 request.user 的网球社只读查询工具集。主责：周启泰。对应 UC-18、SEC-REQ-02、SEC-REQ-14、SEC-REQ-15、R05~R07。"""
from datetime import date, timedelta
import re

from django.db.models import Exists, Q
from django.urls import reverse
from django.utils import timezone

from guide.models import GuideCategory, GuideEntry
from leave.models import LeaveRequest, LeaveStatus
from matches.catalog import catalog
from matches.leave_bridge import active_leave_subquery, effective_start_expr
from matches.models import STAFF_ROLES, Fixture, Registration
from org.models import Role

PHASE_LABELS = {
    "draft": "草稿（仅工作人员可见）",
    "open": "报名中",
    "upcoming": "报名未开始",
    "closed": "报名已截止",
}

CATEGORY_KEYWORDS = {
    GuideCategory.RULES: ("规则", "计分", "抢七", "发球", "占先", "平分", "局", "盘", "出界", "单打规则"),
    GuideCategory.COURTS: ("场地", "球场", "硬地", "灯光", "开放", "预约", "几号场", "东区", "西区"),
    GuideCategory.EQUIPMENT: ("装备", "球拍", "网球拍", "球鞋", "网球鞋", "球线", "磅数", "手胶", "器材"),
    GuideCategory.CLUB: ("社团", "网球社", "简介", "介绍", "招新", "日常", "联系"),
}


def tool_tennis_guide(query):
    """只读检索已向网球社核实公开的指南条目，自动剥离未核实的开放时间与联系人（UC-17、A03）。"""
    text = (query or "").strip().lower()
    verified_entries = list(
        GuideEntry.objects.filter(is_verified=True).order_by("category", "-verified_date", "-pk")
    )
    matched_categories = {
        cat
        for cat, words in CATEGORY_KEYWORDS.items()
        if any(word in text for word in words)
    }
    matched = []
    for entry in verified_entries:
        haystack = f"{entry.get_category_display()} {entry.title} {entry.content}".lower()
        if entry.category in matched_categories or (
            text and any(tok in haystack for tok in re.split(r"\s+", text) if len(tok) >= 2)
        ):
            matched.append(entry)

    selected = matched or verified_entries
    items = [
        {
            "id": item.pk,
            "category": item.category,
            "category_label": item.get_category_display(),
            "title": item.title,
            "content": item.content,
            "source_note": item.source_note,
            "verified_date": item.verified_date.strftime("%Y-%m-%d") if item.verified_date else "",
            "open_hours": item.public_open_hours,
            "contact_info": item.public_contact_info,
            "url": reverse("guide-detail", args=[item.pk]),
        }
        for item in selected[:4]
    ]
    return {
        "tool": "tennis_guide",
        "matched_specific": bool(matched),
        "items": items,
        "guide_url": reverse("guide-list"),
    }


def tool_visible_tournaments(user, *, open_only=False, asking_claim=False):
    """严格复用 matches.catalog.catalog(user) 查询网球单打赛事，区分选手报名状态与主裁认领空缺（R06）。"""
    now = timezone.now()
    events = catalog(user)
    if open_only:
        events = events.filter(phase="open")
    rows = []
    for event in events[:10]:
        row = {
            "id": event.pk,
            "name": event.name,
            "phase": event.phase,
            "phase_label": PHASE_LABELS.get(event.phase, event.phase),
            "format_note": event.format_note,
            "signup_start": timezone.localtime(event.signup_start).strftime("%Y-%m-%d %H:%M"),
            "signup_end": timezone.localtime(event.signup_end).strftime("%Y-%m-%d %H:%M"),
            "schedule_count": getattr(event, "schedule_count", 0),
            "registered": bool(getattr(event, "registered", False)),
            "url": reverse("tournament-detail", args=[event.pk]),
        }
        if user.role == Role.REFEREE or asking_claim:
            vacant_count = (
                Fixture.objects.filter(
                    tournament=event,
                    tournament__published=True,
                    schedule_published=True,
                    result_published=False,
                    referee__isnull=True,
                )
                .filter(Q(scheduled_at__isnull=True) | Q(scheduled_at__gte=now))
                .count()
            )
            row["unassigned_referee_matches"] = vacant_count
        rows.append(row)

    claimable_fixtures = []
    if asking_claim or user.role == Role.REFEREE:
        vacant_qs = (
            Fixture.objects.filter(
                tournament__published=True,
                schedule_published=True,
                result_published=False,
                referee__isnull=True,
            )
            .filter(Q(scheduled_at__isnull=True) | Q(scheduled_at__gte=now))
            .annotate(needs_adjustment=Exists(active_leave_subquery()))
            .filter(needs_adjustment=False)
            .select_related("tournament", "player_a", "player_b")
            .order_by("scheduled_at", "pk")[:8]
        )
        for f in vacant_qs:
            ev_closed = f.tournament.signup_end < now
            claimable_fixtures.append(
                {
                    "id": f.pk,
                    "tournament_id": f.tournament_id,
                    "tournament_name": f.tournament.name,
                    "signup_phase_label": "选手报名已截止" if ev_closed else "赛事进行中",
                    "matchup": f"{f.player_a.username} 对 {f.player_b.username}",
                    "court": f.court or "场地待定",
                    "scheduled_at": (
                        timezone.localtime(f.scheduled_at).strftime("%Y-%m-%d %H:%M")
                        if f.scheduled_at
                        else "时间待定"
                    ),
                    "url": f"{reverse('tournament-detail', args=[f.tournament_id])}#schedule",
                }
            )

    return {
        "tool": "visible_tournaments",
        "open_only": open_only,
        "asking_claim": asking_claim,
        "items": rows,
        "claimable_fixtures": claimable_fixtures,
    }


def tool_personal_schedule(user):
    """按登录身份查询本人未来赛程、执裁安排或待调赛概况；先过滤未来场次再排序截取（R05）。"""
    now = timezone.now()
    if user.role == Role.PLAYER:
        regs = list(
            Registration.objects.visible_to(user)
            .select_related("tournament")
            .order_by("-pk")[:10]
        )
        fixtures = list(
            Fixture.objects.filter(
                tournament__published=True,
                schedule_published=True,
                result_published=False,
                scheduled_at__gte=now,
            )
            .annotate(needs_adjustment=Exists(active_leave_subquery()))
            .filter(Q(player_a=user) | Q(player_b=user))
            .select_related("tournament", "player_a", "player_b", "referee")
            .order_by("scheduled_at", "pk")[:10]
        )
        return {
            "tool": "my_schedule",
            "role": user.role,
            "registrations": [
                {
                    "id": r.pk,
                    "tournament_id": r.tournament_id,
                    "tournament_name": r.tournament.name,
                    "url": reverse("tournament-detail", args=[r.tournament_id]),
                }
                for r in regs
            ],
            "fixtures": [
                {
                    "id": f.pk,
                    "tournament_id": f.tournament_id,
                    "tournament_name": f.tournament.name,
                    "status": "请假已批准，待工作人员调整" if f.needs_adjustment else "已安排待开赛",
                    "opponent": f.player_b.username if f.player_a_id == user.pk else f.player_a.username,
                    "court": f.court or "场地待定",
                    "scheduled_at": timezone.localtime(f.scheduled_at).strftime("%Y-%m-%d %H:%M"),
                    "referee": f.referee.username if f.referee_id else "主裁空缺待认领",
                    "url": f"{reverse('tournament-detail', args=[f.tournament_id])}#schedule",
                }
                for f in fixtures
            ],
        }

    if user.role == Role.REFEREE:
        assigned = list(
            Fixture.objects.filter(
                referee=user,
                tournament__published=True,
                schedule_published=True,
                result_published=False,
                scheduled_at__gte=now,
            )
            .annotate(needs_adjustment=Exists(active_leave_subquery()))
            .select_related("tournament", "player_a", "player_b")
            .order_by("scheduled_at", "pk")[:10]
        )
        vacant = list(
            Fixture.objects.filter(
                referee__isnull=True,
                tournament__published=True,
                schedule_published=True,
                result_published=False,
                scheduled_at__gte=now,
            )
            .annotate(needs_adjustment=Exists(active_leave_subquery()))
            .filter(needs_adjustment=False)
            .select_related("tournament", "player_a", "player_b")
            .order_by("scheduled_at", "pk")[:8]
        )
        return {
            "tool": "my_schedule",
            "role": user.role,
            "assigned": [
                {
                    "id": f.pk,
                    "tournament_id": f.tournament_id,
                    "tournament_name": f.tournament.name,
                    "status": "请假已批准，待工作人员调整" if f.needs_adjustment else "已认领待执裁",
                    "matchup": f"{f.player_a.username} 对 {f.player_b.username}",
                    "court": f.court or "场地待定",
                    "scheduled_at": timezone.localtime(f.scheduled_at).strftime("%Y-%m-%d %H:%M"),
                    "url": f"{reverse('tournament-detail', args=[f.tournament_id])}#schedule",
                }
                for f in assigned
            ],
            "vacant": [
                {
                    "id": f.pk,
                    "tournament_id": f.tournament_id,
                    "tournament_name": f.tournament.name,
                    "matchup": f"{f.player_a.username} 对 {f.player_b.username}",
                    "court": f.court or "场地待定",
                    "scheduled_at": timezone.localtime(f.scheduled_at).strftime("%Y-%m-%d %H:%M"),
                    "url": f"{reverse('tournament-detail', args=[f.tournament_id])}#schedule",
                }
                for f in vacant
            ],
        }

    if user.role in STAFF_ROLES:
        published_events = catalog(user).filter(published=True)
        flagged = list(
            Fixture.objects.filter(tournament__published=True, result_published=False)
            .annotate(has_approved_leave=Exists(active_leave_subquery()))
            .filter(has_approved_leave=True)
            .select_related("tournament", "player_a", "player_b")
            .order_by("scheduled_at", "pk")[:8]
        )
        draft_schedules = Fixture.objects.filter(
            tournament__published=True,
            schedule_published=False,
        ).count()
        return {
            "tool": "my_schedule",
            "role": user.role,
            "published_tournaments": published_events.count(),
            "draft_schedule_count": draft_schedules,
            "reassignment_needed": [
                {
                    "fixture_id": f.pk,
                    "tournament_id": f.tournament_id,
                    "tournament_name": f.tournament.name,
                    "matchup": f"{f.player_a.username} 对 {f.player_b.username}",
                    "court": f.court or "场地待定",
                    "scheduled_at": (
                        timezone.localtime(f.scheduled_at).strftime("%Y-%m-%d %H:%M")
                        if f.scheduled_at
                        else "时间待定"
                    ),
                    "url": reverse("assistant-reassignment-workflow", args=[f.pk]),
                }
                for f in flagged
            ],
        }

    return {"tool": "my_schedule", "role": user.role}


def tool_leave_status(user):
    """本地只读查询本人请假审批进度，不回显私人事由，更不转换为草稿（R07、SEC-REQ-15）。"""
    if user.role not in {Role.PLAYER, Role.REFEREE}:
        return {
            "tool": "leave_status",
            "eligible": False,
            "items": [],
            "message": "当前角色无个人参赛或执裁请假申请记录；审批请前往「请假管理」，调赛请前往赛事详情「排赛管理」。",
        }
    status_map = dict(LeaveStatus.choices)
    rows = list(
        LeaveRequest.objects.filter(applicant=user)
        .annotate(_orig_start=effective_start_expr())
        .order_by("-pk")
        .values(
            "pk", "fixture_id", "fixture__tournament__name", "status", "reject_reason",
            "_orig_start", "original_role", "snapshot_inferred",
        )[:8]
    )
    items = []
    for row in rows:
        orig_text = (
            timezone.localtime(row["_orig_start"]).strftime("%Y-%m-%d %H:%M")
            if row["_orig_start"]
            else "原时间待核对"
        )
        line = (
            f"请假单 #{row['pk']} · {row['fixture__tournament__name']} 第 {row['fixture_id']} 场"
            f"（原时段 {orig_text}）：{status_map.get(row['status'], row['status'])}"
        )
        identity = {"player": "选手", "referee": "主裁"}.get(row["original_role"], "待核实")
        line += f" · 原身份 {identity}"
        if row["snapshot_inferred"]:
            line += "（历史原时段、身份待核实）"
        if row["status"] == LeaveStatus.REJECTED and row["reject_reason"]:
            line += f"（驳回说明：{row['reject_reason']}）"
        items.append(line)
    return {
        "tool": "leave_status",
        "eligible": True,
        "items": items,
    }


def _extract_concise_reason(raw_note):
    cleaned = re.sub(
        r"^(请|麻烦|帮我|请帮我|替我|帮忙)?(起草|写|生成|拟)(一段|一份|一个|条)?",
        "",
        (raw_note or "").strip(),
    )
    cleaned = re.sub(r"(的)?(裁判|选手|比赛)?请假(说明|文案|申请|事由|理由).*$", "", cleaned).strip(" ，,。：:；;")
    return cleaned if 2 <= len(cleaned) <= 120 else "个人时间安排冲突，无法按时到场"


def tool_leave_reason_template(user, note):
    """本地核对本人未来场次日期并起草请假说明文案：时间不明或同日多场先要求确认，绝不自动建单（UC-15、UC-18、R07）。"""
    if user.role not in {Role.PLAYER, Role.REFEREE}:
        return {
            "tool": "leave_draft",
            "eligible": False,
            "message": "当前角色无需提交选手或裁判请假申请；如需处理获批请假后的场次调整，请前往赛事「排赛管理」使用调赛建议。",
        }

    base_qs = Fixture.objects.filter(
        tournament__published=True,
        schedule_published=True,
        result_published=False,
        scheduled_at__gte=timezone.now(),
    ).select_related("tournament")
    if user.role == Role.PLAYER:
        base_qs = base_qs.filter(Q(player_a=user) | Q(player_b=user))
        role_title = "参赛选手"
    else:
        base_qs = base_qs.filter(referee=user)
        role_title = "执裁主裁"

    text = (note or "").strip()
    number_match = re.search(r"第\s*(\d+)\s*场(?!地)|(?:场次(?:编号)?\s*[:：]?\s*#?|#)\s*(\d+)", text)
    date_match = re.search(r"(?:(\d{4})[年/-])?(\d{1,2})[月/-](\d{1,2})日?", text)
    day_match = re.search(r"(本|这|下)?(?:星期|周|礼拜)([一二三四五六日天])", text)
    relative_date = any(keyword in text for keyword in ("今天", "明天", "后天"))

    if number_match:
        fixture_number = number_match.group(1) or number_match.group(2)
        if len(fixture_number) > 9:
            return {"tool": "leave_draft", "eligible": False, "message": "场次编号无效，请核对场次后重试（未提交不会创建请假单）。"}
        base_qs = base_qs.filter(pk=int(fixture_number))

    if date_match:
        raw_year, raw_month, raw_day = date_match.group(1), date_match.group(2), date_match.group(3)
        check_year = int(raw_year) if raw_year else timezone.localdate().year
        try:
            parsed_date = date(check_year, int(raw_month), int(raw_day))
        except ValueError:
            return {
                "tool": "leave_draft",
                "eligible": False,
                "message": "所指定的日期不存在或格式有误，请先核对比赛日期后再起草（未提交不会创建请假单）。",
            }
        if raw_year:
            base_qs = base_qs.filter(scheduled_at__date=parsed_date)
        else:
            base_qs = base_qs.filter(scheduled_at__month=parsed_date.month, scheduled_at__day=parsed_date.day)

    if day_match:
        weekday = "一二三四五六日".index(day_match.group(2).replace("天", "日"))
        today = timezone.localdate()
        if day_match.group(1):
            offset = weekday - today.weekday() + (7 if day_match.group(1) == "下" else 0)
            base_qs = base_qs.filter(scheduled_at__date=today + timedelta(days=offset))
        else:
            base_qs = base_qs.filter(scheduled_at__iso_week_day=weekday + 1)

    for keyword, offset in (("今天", 0), ("明天", 1), ("后天", 2)):
        if keyword in text:
            base_qs = base_qs.filter(scheduled_at__date=timezone.localdate() + timedelta(days=offset))

    for period, hours in (("上午", (0, 11)), ("早上", (0, 11)), ("下午", (12, 17)), ("晚上", (18, 23))):
        if period in text:
            base_qs = base_qs.filter(scheduled_at__hour__range=hours)

    matches = list(base_qs.order_by("scheduled_at", "pk")[:6])
    if not matches:
        return {
            "tool": "leave_draft",
            "eligible": False,
            "message": "未找到与该时间匹配的本人待赛或执裁场次，请核对日期或指定场次编号（未提交不会创建请假单）。",
        }
    if not (number_match or date_match or day_match or relative_date) or len(matches) > 1:
        options = "、".join(
            f"第 {f.pk} 场（{f.tournament.name}，{timezone.localtime(f.scheduled_at):%Y-%m-%d %H:%M}，{f.court or '场地待定'}）"
            for f in matches
        )
        return {
            "tool": "leave_draft",
            "eligible": False,
            "message": f"请先确认具体场次：{options}。请提供明确日期或指定具体场次编号（如“第 {matches[0].pk} 场”）后再起草，助手不会自动提交请假单。",
        }

    target = matches[0]
    existing = (
        LeaveRequest.objects.annotate(_orig_start=effective_start_expr())
        .filter(
            applicant=user,
            fixture=target,
            _orig_start=target.scheduled_at,
            status__in=(LeaveStatus.PENDING, LeaveStatus.APPROVED),
        )
        .values("pk", "status")
        .first()
    )
    if existing:
        status_label = dict(LeaveStatus.choices).get(existing["status"], existing["status"])
        return {
            "tool": "leave_draft",
            "eligible": False,
            "message": f"第 {target.pk} 场在当前原时段已有有效请假单（#{existing['pk']}，{status_label}），无需重复提交。",
        }

    when_str = timezone.localtime(target.scheduled_at).strftime("%Y-%m-%d %H:%M")
    reason_brief = _extract_concise_reason(text)
    draft_text = (
        f"本人系「{target.tournament.name}」第 {target.pk} 场（原定 {when_str}，{target.court or '待定球场'}）"
        f"的{role_title}，因{reason_brief}，特申请该时段请假，恳请本组管理人员审批并协调后续赛程。"
    )
    return {
        "tool": "leave_draft",
        "eligible": True,
        "fixture": {
            "id": target.pk,
            "tournament_id": target.tournament_id,
            "tournament_name": target.tournament.name,
            "scheduled_at": when_str,
            "court": target.court or "场地待定",
        },
        "draft_text": draft_text,
        "notice": "此文案仅为本地草稿，系统未创建或提交请假单。请复制并前往「请假管理」核对场次后正式提交。",
    }
