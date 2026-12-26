# Generated for Tennis Club Guide (UC-17)

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="GuideEntry",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "category",
                    models.CharField(
                        choices=[
                            ("club", "社团介绍"),
                            ("rules", "网球单打规则"),
                            ("courts", "场地使用说明"),
                            ("equipment", "装备说明"),
                        ],
                        db_index=True,
                        max_length=16,
                        verbose_name="指南栏目",
                    ),
                ),
                ("title", models.CharField(max_length=80, verbose_name="资料标题")),
                ("content", models.TextField(verbose_name="资料内容")),
                (
                    "source_note",
                    models.CharField(
                        blank=True, default="", max_length=120, verbose_name="资料来源"
                    ),
                ),
                (
                    "verified_date",
                    models.DateField(blank=True, null=True, verbose_name="核实日期"),
                ),
                (
                    "is_verified",
                    models.BooleanField(
                        db_index=True, default=False, verbose_name="资料已核实可公开"
                    ),
                ),
                (
                    "open_hours",
                    models.CharField(
                        blank=True, default="", max_length=120, verbose_name="开放时间"
                    ),
                ),
                (
                    "contact_info",
                    models.CharField(
                        blank=True, default="", max_length=120, verbose_name="联系人与方式"
                    ),
                ),
                (
                    "contact_verified",
                    models.BooleanField(
                        default=False, verbose_name="开放时间与联系人已核实"
                    ),
                ),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "updated_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="guide_entries",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "网球社指南",
                "ordering": ["category", "-verified_date", "-pk"],
            },
        ),
    ]
