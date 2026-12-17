"""运动百科与社团专栏业务服务。对应 TM-13（跨社团水平越权防护）。"""
import re

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction

from audit.services import record
from org.models import Role
from org.permissions import require_manager
from sports.models import ALLOWED_ICON_SET, SportProfile

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,23}$")
_UNSET = object()


class SportError(Exception):
    pass


def can_edit_sport(user, sport):
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if user.role == Role.MANAGER:
        return True
    if user.role == Role.STAFF:
        return bool(
            user.work_group_id is not None
            and sport.club_group_id is not None
            and user.work_group_id == sport.club_group_id
        )
    return False


def require_sport_editor(user, sport):
    if not can_edit_sport(user, sport):
        raise PermissionDenied("仅管理员或该运动归属社团的工作人员可编辑此专栏")


def _clean_text(value, label, min_len, max_len):
    text = (value or "").strip()
    if len(text) < min_len or len(text) > max_len:
        if min_len == 0:
            raise SportError(f"{label}长度不能超过 {max_len} 字")
        raise SportError(f"{label}须为 {min_len} 至 {max_len} 字")
    return text


def _validate_fields(
    *,
    name,
    english_name,
    icon_name,
    difficulty,
    tagline,
    overview,
    rules_summary,
    equipment_guide,
    campus_venues,
    club_intro,
    sort_order=None,
):
    cleaned = {
        "name": _clean_text(name, "运动名称", 1, 40),
        "english_name": _clean_text(english_name, "英文副标", 0, 40),
        "icon_name": (icon_name or "racket").strip(),
        "difficulty": (difficulty or SportProfile.Difficulty.ALL).strip(),
        "tagline": _clean_text(tagline, "一句话导览", 1, 100),
        "overview": _clean_text(overview, "运动简介", 1, 2000),
        "rules_summary": _clean_text(rules_summary, "核心计分规则", 1, 2000),
        "equipment_guide": _clean_text(equipment_guide, "新手装备指南", 1, 2000),
        "campus_venues": _clean_text(campus_venues, "校内场地分布", 1, 160),
        "club_intro": _clean_text(club_intro, "社团介绍", 0, 1500),
    }
    if cleaned["icon_name"] not in ALLOWED_ICON_SET:
        raise SportError("请选择有效的运动图标")
    if cleaned["difficulty"] not in SportProfile.Difficulty.values:
        raise SportError("请选择有效的上手难度")
    if sort_order is not None:
        if not isinstance(sort_order, int) or sort_order < 0 or sort_order > 999:
            raise SportError("排序权重须为 0 至 999 的整数")
        cleaned["sort_order"] = sort_order
    return cleaned


@transaction.atomic
def create_sport_profile(
    actor,
    *,
    slug,
    name,
    english_name="",
    icon_name="racket",
    difficulty=SportProfile.Difficulty.ALL,
    tagline,
    overview,
    rules_summary,
    equipment_guide,
    campus_venues,
    club_group=None,
    club_intro="",
    sort_order=10,
    ip=None,
):
    require_manager(actor)
    clean_slug = (slug or "").strip().lower()
    if not SLUG_RE.match(clean_slug):
        raise SportError("项目标识须为 2 至 24 位小写字母、数字或连字符，且以字母或数字开头")
    cleaned = _validate_fields(
        name=name,
        english_name=english_name,
        icon_name=icon_name,
        difficulty=difficulty,
        tagline=tagline,
        overview=overview,
        rules_summary=rules_summary,
        equipment_guide=equipment_guide,
        campus_venues=campus_venues,
        club_intro=club_intro,
        sort_order=sort_order,
    )
    if SportProfile.objects.filter(slug=clean_slug).exists():
        raise SportError("该项目标识已存在")
    if SportProfile.objects.filter(name=cleaned["name"]).exists():
        raise SportError("该运动名称已存在")
    if club_group is not None and SportProfile.objects.filter(club_group=club_group).exists():
        raise SportError("所选社团已绑定其他运动专栏")
    try:
        sport = SportProfile.objects.create(
            slug=clean_slug,
            club_group=club_group,
            **cleaned,
        )
    except IntegrityError as exc:
        raise SportError("运动专栏保存失败，请检查标识、名称或社团是否重复") from exc
    record(
        actor=actor,
        action="sport_create",
        ip=ip,
        after=f"sport={sport.slug} name={sport.name} club={sport.club_group_id}",
    )
    return sport


@transaction.atomic
def update_sport_profile(
    actor,
    sport,
    *,
    name,
    english_name="",
    icon_name="racket",
    difficulty=SportProfile.Difficulty.ALL,
    tagline,
    overview,
    rules_summary,
    equipment_guide,
    campus_venues,
    club_intro="",
    sort_order=None,
    club_group=_UNSET,
    ip=None,
):
    require_sport_editor(actor, sport)
    is_manager = actor.role == Role.MANAGER
    cleaned = _validate_fields(
        name=name,
        english_name=english_name,
        icon_name=icon_name,
        difficulty=difficulty,
        tagline=tagline,
        overview=overview,
        rules_summary=rules_summary,
        equipment_guide=equipment_guide,
        campus_venues=campus_venues,
        club_intro=club_intro,
        sort_order=sort_order if is_manager and sort_order is not None else None,
    )
    if SportProfile.objects.exclude(pk=sport.pk).filter(name=cleaned["name"]).exists():
        raise SportError("该运动名称已被其他专栏使用")

    before = f"sport={sport.slug} name={sport.name} club={sport.club_group_id}"
    for key, value in cleaned.items():
        setattr(sport, key, value)

    # TM-13: Only manager can change club_group binding; staff submissions never alter club_group.
    if is_manager and club_group is not _UNSET:
        if club_group is not None and (
            SportProfile.objects.exclude(pk=sport.pk).filter(club_group=club_group).exists()
        ):
            raise SportError("所选社团已绑定其他运动专栏")
        sport.club_group = club_group

    try:
        sport.save()
    except IntegrityError as exc:
        raise SportError("运动专栏更新失败，请检查名称或社团绑定是否冲突") from exc

    record(
        actor=actor,
        action="sport_update",
        ip=ip,
        before=before,
        after=f"sport={sport.slug} name={sport.name} club={sport.club_group_id}",
    )
    return sport
