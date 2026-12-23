"""赛事公告模型。主责：周启泰。对应 UC-06、UC-07、SEC-REQ-03。"""
from django.conf import settings
from django.db import models


class AnnouncementStatus(models.TextChoices):
    PUBLISHED = "published", "已发布"
    WITHDRAWN = "withdrawn", "已撤回"


class Announcement(models.Model):
    title = models.CharField(max_length=80)
    body = models.TextField()
    tournament = models.ForeignKey(
        "matches.Tournament",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="announcements",
        verbose_name="关联赛事",
    )
    status = models.CharField(
        max_length=16,
        choices=AnnouncementStatus.choices,
        default=AnnouncementStatus.WITHDRAWN,
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="announcements",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="edited_announcements",
    )
    published_at = models.DateTimeField(null=True, blank=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "公告"

    def __str__(self):
        return self.title
