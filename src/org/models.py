"""工作组、人员档案与四档角色。主责：曾子恒。对应 UC-03、UC-04。"""
from django.contrib.auth.models import AbstractUser
from django.db import models


class Role(models.TextChoices):
    MANAGER = "manager", "管理人员"
    STAFF = "staff", "普通工作人员"
    REFEREE = "referee", "裁判"
    PLAYER = "player", "选手"


class WorkGroup(models.Model):
    name = models.CharField("名称", max_length=40, unique=True)

    class Meta:
        verbose_name = "工作组"

    def __str__(self):
        return self.name


class User(AbstractUser):
    role = models.CharField(
        "角色",
        max_length=16,
        choices=Role.choices,
        default=Role.PLAYER,
    )
    work_group = models.ForeignKey(
        WorkGroup,
        verbose_name="工作组",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="members",
    )

    class Meta:
        verbose_name = "人员"

    def __str__(self):
        return self.username
