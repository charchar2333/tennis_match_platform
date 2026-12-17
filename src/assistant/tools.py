"""强制绑定服务端 request.user 的只读受控工具集。对应 TM-14（纵深防御）。"""
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from leave.models import LeaveRequest, LeaveStatus
from matches.catalog import catalog
from matches.models import STAFF_ROLES, Fixture, Registration
from org.models import Role
from sports.models import SportProfile

PHASE_LABELS = {
    "draft": "草稿（仅管理端可见）",
    "open": "报名中",
    "upcoming": "报名未开始",
    "closed": "报名已截止",
}


def detect_sport_slug(query):
    text = (query or "").lower()
    for profile in SportProfile.objects.order_by("sort_order", "pk"):
        keywords = [profile.name.lower(), profile.slug.lower()]
        if profile.english_name:
            keywords.append(profile.english_name.lower())
        if any(word and word in text for word in keywords):
            return profile.slug
    return None


def tool_sports_encyclopedia(query):
    """受控只读工具 1：检索校园运动百科与社团导览。"""
    text = (query or "").strip().lower()
    profiles = list(SportProfile.objects.select_related("club_group").order_by("sort_order", "pk"))
    matched = []
    for item in profiles:
        haystack = " ".join([
            item.slug,
            item.name,
            item.english_name,
            item.tagline,
            item.campus_venues,
            item.club_group.name if item.club_group_id else "",
        ]).lower()
        if text and (
            item.name.lower() in text
            or item.slug.lower() in text
            or (item.english_name and item.english_name.lower() in text)
            or any(token in haystack for token in text.split() if len(token) >= 2)
        ):
            matched.append(item)
    target = matched or profiles
    items = [
        {
            "slug": item.slug,
            "name": item.name,
            "english_name": item.english_name,
            "difficulty": item.get_difficulty_display(),
            "tagline": item.tagline,
            "overview": item.overview,
            "rules_summary": item.rules_summary,
            "equipment_guide": item.equipment_guide,
            "campus_venues": item.campus_venues,
            "club_name": item.club_group.name if item.club_group_id else "校体育总会统筹",
            "club_intro": item.club_intro,
        }
        for item in target[:5]
    ]
    return {
        "tool": "sports_guide",
        "matched_specific": bool(matched),
        "items": items,
    }


def tool_visible_tournaments(user, sport_slug=None):
    """受控只读工具 2：严格复用 matches.catalog.catalog(user) 查询当前用户可见赛事。"""
    events = catalog(user)
    if sport_slug:
        events = events.filter(sport=sport_slug)
    rows = []
    for event in events[:10]:
        rows.append(
            {
                "id": event.pk,
                "name": event.name,
                "sport": event.sport,
                "sport_label": event.sport_label,
                "phase": event.phase,
                "phase_label": PHASE_LABELS.get(event.phase, event.phase),
                "format_note": event.format_note,
                "host_club": event.host_club.name if event.host_club_id else "",
                "signup_start": timezone.localtime(event.signup_start).strftime("%Y-%m-%d %H:%M"),
                "signup_end": timezone.localtime(event.signup_end).strftime("%Y-%m-%d %H:%M"),
                "schedule_count": getattr(event, "schedule_count", 0),
                "registered": bool(getattr(event, "registered", False)),
                "vacancies": int(getattr(event, "vacancies", 0)),
            }
        )
    return {
        "tool": "visible_tournaments",
        "sport_slug": sport_slug or "",
        "items": rows,
    }


def tool_personal_schedule(user):
    """受控只读工具 3：按服务端角色严格隔离本人报名、赛程、执裁或管理统计。"""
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
            )
            .filter(Q(player_a=user) | Q(player_b=user))
            .select_related("tournament", "player_a", "player_b", "referee", "winner")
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
                    "sport_label": r.tournament.sport_label,
                }
                for r in regs
            ],
            "fixtures": [
                {
                    "id": f.pk,
                    "tournament_name": f.tournament.name,
                    "opponent": f.player_b.username if f.player_a_id == user.pk else f.player_a.username,
                    "court": f.court or "场地待定",
                    "scheduled_at": (
                        timezone.localtime(f.scheduled_at).strftime("%Y-%m-%d %H:%M")
                        if f.scheduled_at
                        else "时间待定"
                    ),
                    "referee": f.referee.username if f.referee_id else "空缺",
                    "result_published": f.result_published,
                    "score_summary": f.score_summary if f.result_published else "",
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
            )
            .select_related("tournament", "player_a", "player_b")
            .order_by("scheduled_at", "pk")[:10]
        )
        vacant = list(
            Fixture.objects.filter(
                referee__isnull=True,
                tournament__published=True,
                schedule_published=True,
                result_published=False,
            )
            .select_related("tournament", "player_a", "player_b")
            .order_by("scheduled_at", "pk")[:8]
        )
        return {
            "tool": "my_schedule",
            "role": user.role,
            "assigned": [
                {
                    "id": f.pk,
                    "tournament_name": f.tournament.name,
                    "matchup": f"{f.player_a.username} 对 {f.player_b.username}",
                    "court": f.court or "场地待定",
                    "scheduled_at": (
                        timezone.localtime(f.scheduled_at).strftime("%Y-%m-%d %H:%M")
                        if f.scheduled_at
                        else "时间待定"
                    ),
                }
                for f in assigned
            ],
            "vacant": [
                {
                    "id": f.pk,
                    "tournament_name": f.tournament.name,
                    "matchup": f"{f.player_a.username} 对 {f.player_b.username}",
                    "court": f.court or "场地待定",
                    "scheduled_at": (
                        timezone.localtime(f.scheduled_at).strftime("%Y-%m-%d %H:%M")
                        if f.scheduled_at
                        else "时间待定"
                    ),
                }
                for f in vacant
            ],
        }

    if user.role in STAFF_ROLES:
        published_events = catalog(user).filter(published=True)
        approved_leave = LeaveRequest.objects.filter(
            fixture_id=OuterRef("pk"),
            status=LeaveStatus.APPROVED,
        )
        flagged = list(
            Fixture.objects.filter(tournament__published=True, result_published=False)
            .annotate(has_approved_leave=Exists(approved_leave))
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
                    "tournament_name": f.tournament.name,
                    "matchup": f"{f.player_a.username} 对 {f.player_b.username}",
                    "court": f.court or "场地待定",
                    "scheduled_at": (
                        timezone.localtime(f.scheduled_at).strftime("%Y-%m-%d %H:%M")
                        if f.scheduled_at
                        else "时间待定"
                    ),
                }
                for f in flagged
            ],
        }

    return {"tool": "my_schedule", "role": user.role}


def tool_leave_reason_template(user, note):
    """受控只读工具 4：仅为本人名下已发布未结束场次起草请假说明文案（绝不直接写库）。"""
    if user.role not in {Role.PLAYER, Role.REFEREE}:
        return {
            "tool": "leave_draft",
            "eligible": False,
            "message": "当前角色无需提交选手/裁判请假申请；如需处理获批请假后的调赛，请前往赛事管理页使用「AI 调赛建议」。",
        }
    base_qs = Fixture.objects.filter(
        tournament__published=True,
        schedule_published=True,
        result_published=False,
    ).select_related("tournament", "player_a", "player_b")
    if user.role == Role.PLAYER:
        upcoming = base_qs.filter(Q(player_a=user) | Q(player_b=user)).order_by("scheduled_at", "pk").first()
        role_title = "参赛选手"
    else:
        upcoming = base_qs.filter(referee=user).order_by("scheduled_at", "pk").first()
        role_title = "执裁主裁"

    clean_note = (note or "").strip()
    if len(clean_note) > 80:
        clean_note = clean_note[:80]
    if upcoming is not None:
        time_text = (
            timezone.localtime(upcoming.scheduled_at).strftime("%Y-%m-%d %H:%M")
            if upcoming.scheduled_at
            else "原定时间"
        )
        draft_text = (
            f"尊敬的赛事组委会管理员：您好！我是「{upcoming.tournament.name}」第 #{upcoming.pk} 场"
            f"（{time_text}，{upcoming.court or '待定场地'}）的{role_title} {user.username}。"
            f"因个人安排存在冲突（事由说明：{clean_note or '临时课程/考试冲突'}），"
            f"特向组委会申请本场请假，敬请审批并协助安排替补或调整赛程。给赛事组织带来的不便深表歉意！"
        )
        fixture_info = {
            "id": upcoming.pk,
            "tournament_name": upcoming.tournament.name,
            "scheduled_at": time_text,
            "court": upcoming.court or "待定场地",
        }
    else:
        draft_text = (
            f"尊敬的赛事组委会管理员：您好！我是{role_title} {user.username}。"
            f"因个人时间冲突（事由说明：{clean_note or '临时课程/考试冲突'}），"
            f"特申请对应已发布场次请假，烦请管理员审核。感谢理解与支持！"
        )
        fixture_info = None
    return {
        "tool": "leave_draft",
        "eligible": True,
        "fixture": fixture_info,
        "draft_text": draft_text,
        "notice": "本工具仅生成文案草稿，不会自动提交请假单；请核对后前往「请假管理」页面手动提交。",
    }
