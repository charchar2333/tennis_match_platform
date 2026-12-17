"""赛事公告发布、编辑、撤回与可见范围。主责：周启泰。对应 UC-06、UC-07、SEC-REQ-03、SEC-REQ-07。"""
from django.db import transaction

from audit.services import record
from notice.models import Announcement, AnnouncementStatus
from org.models import Role
from org.permissions import require_role

STAFF_ROLES = (Role.MANAGER, Role.STAFF)
TITLE_LIMIT = 80
BODY_LIMIT = 5000


class AnnouncementError(Exception):
    pass


class DirectAnnouncementStatusError(AnnouncementError):
    def __init__(self):
        super().__init__("请求不得携带目标状态")


def reject_target_status(payload):
    if payload is not None and "status" in payload:
        raise DirectAnnouncementStatusError()


def _clean_content(title, body):
    clean_title = (title or "").strip()
    clean_body = (body or "").strip()
    if not clean_title or len(clean_title) > TITLE_LIMIT:
        raise AnnouncementError(f"公告标题须为 1–{TITLE_LIMIT} 字")
    if not clean_body or len(clean_body) > BODY_LIMIT:
        raise AnnouncementError(f"公告正文须为 1–{BODY_LIMIT} 字")
    return clean_title, clean_body


def visible_announcements(user, status_filter=None):
    queryset = Announcement.objects.select_related("author").order_by("-updated_at", "-pk")
    if user is None or not getattr(user, "is_authenticated", False):
        return queryset.none()
    if user.role in STAFF_ROLES:
        if status_filter in {AnnouncementStatus.PUBLISHED, AnnouncementStatus.WITHDRAWN}:
            return queryset.filter(status=status_filter)
        return queryset
    return queryset.filter(status=AnnouncementStatus.PUBLISHED)


def create_and_publish_announcement(actor, title, body, *, payload=None, ip=None):
    require_role(actor, *STAFF_ROLES)
    reject_target_status(payload)
    clean_title, clean_body = _clean_content(title, body)
    with transaction.atomic():
        announcement = Announcement.objects.create(
            title=clean_title,
            body=clean_body,
            status=AnnouncementStatus.PUBLISHED,
            author=actor,
        )
        record(
            actor=actor,
            action="announcement_publish",
            ip=ip,
            before=AnnouncementStatus.WITHDRAWN,
            after=f"announcement={announcement.pk} {AnnouncementStatus.PUBLISHED}",
        )
    return announcement


def edit_announcement(actor, announcement, title, body, *, payload=None, ip=None):
    require_role(actor, *STAFF_ROLES)
    reject_target_status(payload)
    clean_title, clean_body = _clean_content(title, body)
    with transaction.atomic():
        locked = Announcement.objects.select_for_update().get(pk=announcement.pk)
        locked.title = clean_title
        locked.body = clean_body
        locked.save(update_fields=["title", "body", "updated_at"])
        state = f"announcement={locked.pk} {locked.status}"
        record(
            actor=actor,
            action="announcement_edit",
            ip=ip,
            before=state,
            after=state,
        )
    return locked


def withdraw_announcement(actor, announcement, *, payload=None, ip=None):
    require_role(actor, *STAFF_ROLES)
    reject_target_status(payload)
    with transaction.atomic():
        locked = Announcement.objects.select_for_update().get(pk=announcement.pk)
        if locked.status != AnnouncementStatus.PUBLISHED:
            raise AnnouncementError("仅已发布公告可以撤回")
        locked.status = AnnouncementStatus.WITHDRAWN
        locked.save(update_fields=["status", "updated_at"])
        record(
            actor=actor,
            action="announcement_withdraw",
            ip=ip,
            before=AnnouncementStatus.PUBLISHED,
            after=f"announcement={locked.pk} {AnnouncementStatus.WITHDRAWN}",
        )
    return locked


def publish_announcement(actor, announcement, *, payload=None, ip=None):
    require_role(actor, *STAFF_ROLES)
    reject_target_status(payload)
    with transaction.atomic():
        locked = Announcement.objects.select_for_update().get(pk=announcement.pk)
        if locked.status != AnnouncementStatus.WITHDRAWN:
            raise AnnouncementError("仅已撤回公告可以重新发布")
        locked.status = AnnouncementStatus.PUBLISHED
        locked.save(update_fields=["status", "updated_at"])
        record(
            actor=actor,
            action="announcement_publish",
            ip=ip,
            before=AnnouncementStatus.WITHDRAWN,
            after=f"announcement={locked.pk} {AnnouncementStatus.PUBLISHED}",
        )
    return locked
