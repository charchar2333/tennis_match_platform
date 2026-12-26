# Generated for Tennis Club Assistant & Schedule/Reassignment Drafts (UC-18, UC-19, UC-20)

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ("matches", "0004_tennis_club_schedule_and_scores"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="AIAssistantLog",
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
                    "endpoint",
                    models.CharField(
                        db_index=True, max_length=32, verbose_name="入口标识"
                    ),
                ),
                (
                    "prompt_preview",
                    models.CharField(max_length=200, verbose_name="提问摘要"),
                ),
                (
                    "response_text",
                    models.TextField(blank=True, default="", verbose_name="回答摘要"),
                ),
                (
                    "tools_used",
                    models.CharField(
                        blank=True, default="", max_length=160, verbose_name="本地查询范围"
                    ),
                ),
                (
                    "engine_mode",
                    models.CharField(
                        default="local_query", max_length=24, verbose_name="结果来源"
                    ),
                ),
                (
                    "blocked_reason",
                    models.CharField(
                        blank=True, default="", max_length=60, verbose_name="拦截原因"
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(
                        auto_now_add=True, db_index=True, verbose_name="请求时间"
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="assistant_logs",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="提问用户",
                    ),
                ),
            ],
            options={
                "verbose_name": "赛事助手记录",
                "ordering": ["-created_at", "-pk"],
            },
        ),
        migrations.CreateModel(
            name="AIWorkflowDraft",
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
                    "workflow_type",
                    models.CharField(
                        choices=[
                            ("schedule_plan", "单打排赛草案"),
                            ("leave_reassignment", "请假调赛建议"),
                        ],
                        max_length=24,
                        verbose_name="草案类型",
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("pending", "待人工确认"),
                            ("applied", "已确认生效"),
                            ("discarded", "已放弃或失效"),
                        ],
                        db_index=True,
                        default="pending",
                        max_length=16,
                        verbose_name="草案状态",
                    ),
                ),
                (
                    "engine_mode",
                    models.CharField(
                        default="local_solver", max_length=24, verbose_name="生成方式"
                    ),
                ),
                ("summary", models.TextField(verbose_name="方案摘要")),
                (
                    "source_revision",
                    models.CharField(
                        blank=True, default="", max_length=64, verbose_name="生成时数据版本"
                    ),
                ),
                (
                    "interval_minutes",
                    models.PositiveSmallIntegerField(
                        default=60, verbose_name="场次间隔（分钟）"
                    ),
                ),
                (
                    "meta_json",
                    models.JSONField(default=dict, verbose_name="附加元数据"),
                ),
                (
                    "proposals_json",
                    models.JSONField(default=list, verbose_name="候选方案列表"),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="生成时间"),
                ),
                (
                    "applied_at",
                    models.DateTimeField(blank=True, null=True, verbose_name="确认时间"),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="workflow_drafts",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="生成人",
                    ),
                ),
                (
                    "target_fixture",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="reassignment_drafts",
                        to="matches.fixture",
                        verbose_name="目标场次",
                    ),
                ),
                (
                    "tournament",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="workflow_drafts",
                        to="matches.tournament",
                        verbose_name="目标赛事",
                    ),
                ),
            ],
            options={
                "verbose_name": "排赛与调赛草案",
                "ordering": ["-created_at", "-pk"],
            },
        ),
    ]
