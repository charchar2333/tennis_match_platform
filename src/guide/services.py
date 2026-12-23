"""网球社指南维护与核实过滤服务。主责：周启泰。对应 UC-17、SEC-REQ-03、SEC-REQ-07。"""
from django.db import transaction

from audit.services import record
from guide.models import GuideCategory, GuideEntry
from matches.models import STAFF_ROLES
from org.permissions import require_role

TITLE_LIMIT = 80
CONTENT_LIMIT = 5000
META_LIMIT = 120


class GuideError(Exception):
    pass


def _has_bad_control_chars(text, *, allow_multiline=False):
    allowed = {"\n", "\r", "\t"} if allow_multiline else set()
    return any((ord(ch) < 32 and ch not in allowed) or ord(ch) == 127 for ch in text)


def visible_guides(user, category=None, *, verified_only=False):
    qs = GuideEntry.objects.select_related("updated_by").order_by("category", "-verified_date", "-pk")
    if user is None or not getattr(user, "is_authenticated", False):
        return qs.none()
    if verified_only or user.role not in STAFF_ROLES:
        qs = qs.filter(is_verified=True)
    if category in set(GuideCategory.values):
        qs = qs.filter(category=category)
    return qs


def save_guide_entry(
    actor,
    *,
    category,
    title,
    content,
    source_note="",
    verified_date=None,
    is_verified=False,
    open_hours="",
    contact_info="",
    contact_verified=False,
    entry=None,
    payload=None,
    ip=None,
):
    require_role(actor, *STAFF_ROLES)
    if payload is not None and "status" in payload:
        raise GuideError("请求不得携带非法状态参数")
    if category not in set(GuideCategory.values):
        raise GuideError("请选择有效的指南栏目")
    clean_title = (title or "").strip()
    clean_content = (content or "").strip()
    clean_source = (source_note or "").strip()
    clean_hours = (open_hours or "").strip()
    clean_contact = (contact_info or "").strip()

    if not clean_title or len(clean_title) > TITLE_LIMIT or _has_bad_control_chars(clean_title):
        raise GuideError(f"指南标题须为 1–{TITLE_LIMIT} 字且不含控制字符")
    if not clean_content or len(clean_content) > CONTENT_LIMIT or _has_bad_control_chars(
        clean_content, allow_multiline=True
    ):
        raise GuideError(f"指南内容须为 1–{CONTENT_LIMIT} 字")
    for field_label, val in (("资料来源", clean_source), ("开放时间", clean_hours), ("联系人", clean_contact)):
        if len(val) > META_LIMIT or _has_bad_control_chars(val):
            raise GuideError(f"{field_label}长度不能超过 {META_LIMIT} 字且不含控制字符")

    if is_verified and (not clean_source or verified_date is None):
        raise GuideError("公开展示已核实的指南资料时，必须填写资料来源和核实日期")
    if contact_verified and not is_verified:
        contact_verified = False

    with transaction.atomic():
        if entry is None:
            saved = GuideEntry.objects.create(
                category=category,
                title=clean_title,
                content=clean_content,
                source_note=clean_source,
                verified_date=verified_date,
                is_verified=bool(is_verified),
                open_hours=clean_hours,
                contact_info=clean_contact,
                contact_verified=bool(contact_verified),
                updated_by=actor,
            )
            record(
                actor=actor,
                action="guide_create",
                ip=ip,
                after=f"guide={saved.pk} category={saved.category} verified={saved.is_verified}",
            )
            return saved

        locked = GuideEntry.objects.select_for_update().get(pk=entry.pk)
        before = f"guide={locked.pk} category={locked.category} verified={locked.is_verified}"
        locked.category = category
        locked.title = clean_title
        locked.content = clean_content
        locked.source_note = clean_source
        locked.verified_date = verified_date
        locked.is_verified = bool(is_verified)
        locked.open_hours = clean_hours
        locked.contact_info = clean_contact
        locked.contact_verified = bool(contact_verified)
        locked.updated_by = actor
        locked.save()
        record(
            actor=actor,
            action="guide_update",
            ip=ip,
            before=before,
            after=f"guide={locked.pk} category={locked.category} verified={locked.is_verified}",
        )
        return locked
