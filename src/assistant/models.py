"""AI 工作流草案与限流可观测日志模型。对应 TM-15、TM-16。"""
from django.conf import settings
from django.db import models


class AIWorkflowDraft(models.Model):
    class WorkflowType(models.TextChoices):
        SCHEDULE_PLAN = "schedule_plan", "智能排赛草案"
        LEAVE_REASSIGNMENT = "leave_reassignment", "请假替补调赛草案"

    class Status(models.TextChoices):
        PENDING = "pending", "待人工确认"
        APPLIED = "applied", "已确认落库"
        DISCARDED = "discarded", "已放弃"

    workflow_type = models.CharField("工作流类型", max_length=24, choices=WorkflowType.choices)
    status = models.CharField(
        "草案状态",
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    tournament = models.ForeignKey(
        "matches.Tournament",
        on_delete=models.CASCADE,
        related_name="ai_drafts",
        verbose_name="目标赛事",
    )
    target_fixture = models.ForeignKey(
        "matches.Fixture",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="ai_reassignment_drafts",
        verbose_name="目标场次",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="ai_workflow_drafts",
        verbose_name="发起人",
    )
    engine_mode = models.CharField("执行引擎", max_length=20, default="local_engine")
    summary = models.TextField("编排分析摘要")
    source_revision = models.CharField(max_length=64, blank=True, default="")
    interval_minutes = models.PositiveSmallIntegerField(default=60)
    proposals_json = models.JSONField("候选方案列表", default=list)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    applied_at = models.DateTimeField("确认执行时间", null=True, blank=True)

    class Meta:
        verbose_name = "AI 工作流草案"
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.get_workflow_type_display()} #{self.pk}"


class AIAssistantLog(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ai_logs",
        verbose_name="请求用户",
    )
    endpoint = models.CharField("接口标识", max_length=32, db_index=True)
    prompt_preview = models.CharField("提问摘要", max_length=200)
    response_text = models.TextField("响应内容", blank=True, default="")
    tools_used = models.CharField("调用工具", max_length=160, blank=True, default="")
    engine_mode = models.CharField("执行引擎", max_length=20, default="local_engine")
    blocked_reason = models.CharField("拦截原因", max_length=60, blank=True, default="")
    created_at = models.DateTimeField("请求时间", auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "AI 助手记录"
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.endpoint} #{self.pk}"
