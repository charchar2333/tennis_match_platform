"""赛事公告发布、编辑、撤回与可见范围。主责：周启泰。对应 UC-06、UC-07、SEC-REQ-03、SEC-REQ-07。"""
from django.db import transaction
from django.utils import timezone

from audit.services import record
from matches.models import STAFF_ROLES
from notice.models import Announcement, AnnouncementStatus
from org.permissions import require_role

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


def _has_bad_control_chars(text, *, allow_multiline=False):
    allowed = {"\n", "\r", "\t"} if allow_multiline else set()
    return any((ord(ch) < 32 and ch not in allowed) or ord(ch) == 127 for ch in text)


def _clean_content(title, body, tournament=None):
    clean_title = (title or "").strip()
    clean_body = (body or "").strip()
    if not clean_title or len(clean_title) > TITLE_LIMIT or _has_bad_control_chars(clean_title):
        raise AnnouncementError(f"公告标题须为 1–{TITLE_LIMIT} 字且不含控制字符")
    if not clean_body or len(clean_body) > BODY_LIMIT or _has_bad_control_chars(clean_body, allow_multiline=True):
        raise AnnouncementError(f"公告正文须为 1–{BODY_LIMIT} 字")
    if tournament is not None and not getattr(tournament, "published", False):
        raise AnnouncementError("关联赛事无效，只能选择已发布的网球单打赛事")
    return clean_title, clean_body


def visible_announcements(user, status_filter=None):
    queryset = Announcement.objects.select_related("author", "updated_by", "tournament").order_by(
        "-published_at", "-updated_at", "-pk"
    )
    if user is None or not getattr(user, "is_authenticated", False):
        return queryset.none()
    if user.role in STAFF_ROLES:
        if status_filter in {AnnouncementStatus.PUBLISHED, AnnouncementStatus.WITHDRAWN}:
            return queryset.filter(status=status_filter)
        return queryset
    return queryset.filter(status=AnnouncementStatus.PUBLISHED)


def create_and_publish_announcement(actor, title, body, *, tournament=None, payload=None, ip=None):
    require_role(actor, *STAFF_ROLES)
    reject_target_status(payload)
    clean_title, clean_body = _clean_content(title, body, tournament)
    now = timezone.now()
    with transaction.atomic():
        announcement = Announcement.objects.create(
            title=clean_title,
            body=clean_body,
            tournament=tournament,
            status=AnnouncementStatus.PUBLISHED,
            author=actor,
            updated_by=actor,
            published_at=now,
        )
        event_tag = f" tournament={tournament.pk}" if tournament else ""
        record(
            actor=actor,
            action="announcement_publish",
            ip=ip,
            before=AnnouncementStatus.WITHDRAWN,
            after=f"announcement={announcement.pk}{event_tag} {AnnouncementStatus.PUBLISHED}",
        )
    return announcement


def edit_announcement(actor, announcement, title, body, *, tournament=None, payload=None, ip=None):
    require_role(actor, *STAFF_ROLES)
    reject_target_status(payload)
    clean_title, clean_body = _clean_content(title, body, tournament)
    with transaction.atomic():
        locked = Announcement.objects.select_for_update().get(pk=announcement.pk)
        if locked.status == AnnouncementStatus.WITHDRAWN:
            raise AnnouncementError("该公告已撤回，不能继续修改")
        before_state = f"announcement={locked.pk} tournament={locked.tournament_id} {locked.status}"
        locked.title = clean_title
        locked.body = clean_body
        locked.tournament = tournament
        locked.updated_by = actor
        locked.save(update_fields=["title", "body", "tournament", "updated_by", "updated_at"])
        after_state = f"announcement={locked.pk} tournament={locked.tournament_id} {locked.status}"
        record(
            actor=actor,
            action="announcement_edit",
            ip=ip,
            before=before_state,
            after=after_state,
        )
    return locked


def withdraw_announcement(actor, announcement, *, payload=None, ip=None):
    require_role(actor, *STAFF_ROLES)
    reject_target_status(payload)
    with transaction.atomic():
        locked = Announcement.objects.select_for_update().get(pk=announcement.pk)
        if locked.status != AnnouncementStatus.PUBLISHED:
            raise AnnouncementError("该公告已撤回")
        locked.status = AnnouncementStatus.WITHDRAWN
        locked.withdrawn_at = timezone.now()
        locked.updated_by = actor
        locked.save(update_fields=["status", "withdrawn_at", "updated_by", "updated_at"])
        record(
            actor=actor,
            action="announcement_withdraw",
            ip=ip,
            before=AnnouncementStatus.PUBLISHED,
            after=f"announcement={locked.pk} {AnnouncementStatus.WITHDRAWN}",
        )
    return locked
