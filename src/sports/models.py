"""校园运动项目百科与社团归属模型。"""
from django.db import models

ALLOWED_ICON_NAMES = (
    ("racket", "网球拍"),
    ("shuttle", "羽毛球"),
    ("paddle", "球拍 / 匹克球"),
    ("hoop", "篮球"),
    ("court", "球场"),
    ("cup", "奖杯"),
    ("book", "运动百科"),
)
ALLOWED_ICON_SET = {key for key, _ in ALLOWED_ICON_NAMES}


class SportProfile(models.Model):
    class Difficulty(models.TextChoices):
        BEGINNER = "beginner", "零基础友好"
        INTERMEDIATE = "intermediate", "进阶对抗"
        ALL = "all", "全水平皆宜"

    slug = models.SlugField("项目标识", max_length=24, unique=True)
    name = models.CharField("运动名称", max_length=40, unique=True)
    english_name = models.CharField("英文副标", max_length=40, blank=True, default="")
    icon_name = models.CharField("图标标识", max_length=24, default="racket")
    difficulty = models.CharField(
        "上手难度",
        max_length=16,
        choices=Difficulty.choices,
        default=Difficulty.ALL,
    )
    tagline = models.CharField("一句话导览", max_length=100)
    overview = models.TextField("运动简介")
    rules_summary = models.TextField("核心计分规则")
    equipment_guide = models.TextField("新手装备指南")
    campus_venues = models.CharField("校内场地分布", max_length=160)
    club_group = models.OneToOneField(
        "org.WorkGroup",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="sport_profile",
        verbose_name="归属社团",
    )
    club_intro = models.TextField("社团介绍", blank=True, default="")
    sort_order = models.PositiveSmallIntegerField("排序权重", default=10)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        verbose_name = "运动专栏"
        ordering = ["sort_order", "pk"]

    def __str__(self):
        return self.name
