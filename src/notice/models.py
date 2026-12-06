"""公告模型，与类图一致。发布流程尚未实现。主责：周启泰。"""
from django.conf import settings
from django.db import models


class AnnouncementStatus(models.TextChoices):
    PUBLISHED = "published", "已发布"
    WITHDRAWN = "withdrawn", "已撤回"


class Announcement(models.Model):
    title = models.CharField(max_length=80)
    body = models.TextField()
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
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "公告"
