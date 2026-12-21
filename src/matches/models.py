"""赛事、报名与场次。主责：周启泰。"""
from hashlib import sha256

from django.conf import settings
from django.db import models

from org.models import Role

STAFF_ROLES = (Role.MANAGER, Role.STAFF)


DEFAULT_SPORT_LABELS = {
    "tennis": "网球",
    "badminton": "羽毛球",
    "table-tennis": "乒乓球",
    "pickleball": "匹克球",
    "basketball-1v1": "篮球单挑",
}

DEFAULT_SPORT_ICONS = {
    "tennis": "racket",
    "badminton": "shuttle",
    "table-tennis": "paddle",
    "pickleball": "paddle",
    "basketball-1v1": "hoop",
}


class Tournament(models.Model):
    class EventType(models.TextChoices):
        SINGLES = "singles", "单打"

    name = models.CharField(max_length=80)
    sport = models.CharField("运动项目", max_length=24, default="tennis", db_index=True)
    host_club = models.ForeignKey(
        "org.WorkGroup",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="hosted_tournaments",
        verbose_name="承办社团",
    )
    format_note = models.CharField("赛制说明", max_length=80, blank=True, default="")
    event_type = models.CharField(
        max_length=12, choices=EventType.choices, default=EventType.SINGLES
    )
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

    @property
    def sport_profile(self):
        if not hasattr(self, "_sport_profile_cache"):
            from sports.models import SportProfile

            self._sport_profile_cache = SportProfile.objects.filter(slug=self.sport).first()
        return self._sport_profile_cache

    @property
    def sport_label(self):
        profile = self.sport_profile
        if profile is not None:
            return profile.name
        return DEFAULT_SPORT_LABELS.get(self.sport, "网球")

    @property
    def sport_icon(self):
        profile = self.sport_profile
        if profile is not None:
            return profile.icon_name
        return DEFAULT_SPORT_ICONS.get(self.sport, "racket")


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
    # Manual schedules have a start time only. Preserve the spacing chosen for generated draws.
    interval_minutes = models.PositiveSmallIntegerField(default=0, editable=False)
    schedule_published = models.BooleanField(default=False)
    result_published = models.BooleanField(default=False)
    winner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="fixtures_won",
    )
    score_summary = models.CharField("比分详情", max_length=60, blank=True, default="")

    class Meta:
        verbose_name = "场次"

    @property
    def revision(self):
        state = (
            self.pk, self.player_a_id, self.player_b_id, self.referee_id,
            self.scheduled_at.timestamp() if self.scheduled_at else None,
            self.court, self.interval_minutes, self.schedule_published,
            self.winner_id, self.score_summary, self.result_published,
        )
        return sha256(repr(state).encode()).hexdigest()

    @property
    def loser(self):
        if self.winner_id == self.player_a_id:
            return self.player_b
        if self.winner_id == self.player_b_id:
            return self.player_a
        return None
