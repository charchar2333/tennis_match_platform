"""赛事、报名与场次。主责：周启泰。"""
from hashlib import sha256

from django.conf import settings
from django.db import models
from django.utils import timezone

from org.models import Role

STAFF_ROLES = (Role.MANAGER, Role.STAFF)


def claimable_fixture_q(now=None, prefix="", *, include_tournament=True):
    """统一的可认领主裁场次查询条件（UC-12、UC-18）：
    赛事已发布、赛程已发布、赛果未发布、主裁空缺，且已设定开赛时间且尚未超过开赛时刻（含开赛时刻）。
    """
    current = now if now is not None else timezone.now()
    criteria = {
        f"{prefix}schedule_published": True,
        f"{prefix}result_published": False,
        f"{prefix}referee__isnull": True,
        f"{prefix}scheduled_at__isnull": False,
        f"{prefix}scheduled_at__gte": current,
    }
    if include_tournament:
        criteria[f"{prefix}tournament__published"] = True
    return models.Q(**criteria)


class Tournament(models.Model):
    class EventType(models.TextChoices):
        SINGLES = "singles", "网球单打"

    name = models.CharField(max_length=80)
    event_type = models.CharField(
        max_length=12, choices=EventType.choices, default=EventType.SINGLES
    )
    format_note = models.CharField("赛制说明", max_length=80, blank=True, default="")
    signup_start = models.DateTimeField()
    signup_end = models.DateTimeField()
    published = models.BooleanField(default=False)

    class Meta:
        verbose_name = "赛事"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(event_type="singles"), name="tournament_singles_only"
            ),
        ]

    def __str__(self):
        return self.name


class RegistrationQuerySet(models.QuerySet):
    def visible_to(self, user):
        if user is None or not getattr(user, "is_authenticated", False):
            return self.none()
        if user.role in {Role.MANAGER, Role.STAFF}:
            return self
        if user.role == Role.PLAYER:
            return self.filter(player=user)
        return self.none()


class Registration(models.Model):
    tournament = models.ForeignKey(
        Tournament,
        on_delete=models.CASCADE,
        related_name="registrations",
    )
    player = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="registrations",
    )

    objects = RegistrationQuerySet.as_manager()

    class Meta:
        verbose_name = "报名"
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "player"],
                name="unique_registration_per_player",
            )
        ]


class Fixture(models.Model):
    tournament = models.ForeignKey(
        Tournament,
        on_delete=models.CASCADE,
        related_name="fixtures",
    )
    player_a = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="fixtures_as_a",
    )
    player_b = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="fixtures_as_b",
    )
    referee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="fixtures_as_referee",
    )
    court = models.CharField(max_length=40, blank=True)
    scheduled_at = models.DateTimeField(null=True, blank=True)
    interval_minutes = models.PositiveSmallIntegerField("场次间隔（分钟）", default=0)
    schedule_published = models.BooleanField(default=False)
    result_published = models.BooleanField(default=False)
    winner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="fixtures_won",
    )
    score_summary = models.CharField("比分", max_length=60, blank=True, default="")

    class Meta:
        verbose_name = "场次"

    @property
    def revision(self):
        state = (
            self.pk,
            self.player_a_id,
            self.player_b_id,
            self.referee_id,
            self.scheduled_at.timestamp() if self.scheduled_at else None,
            self.court,
            self.interval_minutes,
            self.schedule_published,
            self.winner_id,
            self.score_summary,
            self.result_published,
        )
        return sha256(repr(state).encode()).hexdigest()

    @property
    def loser(self):
        if self.winner_id == self.player_a_id:
            return self.player_b
        if self.winner_id == self.player_b_id:
            return self.player_a
        return None

    def is_claimable(self, now=None):
        current = now if now is not None else timezone.now()
        return bool(
            self.tournament.published
            and self.schedule_published
            and not self.result_published
            and self.referee_id is None
            and self.scheduled_at is not None
            and self.scheduled_at >= current
        )

    def can_record_result(self, now=None):
        current = now if now is not None else timezone.now()
        return bool(
            self.tournament.published
            and self.schedule_published
            and not self.result_published
            and self.scheduled_at is not None
            and self.scheduled_at <= current
        )
