"""网球赛事助手工作流草案与只读限流记录模型。主责：周启泰。对应 UC-18~20、SEC-REQ-13~15。"""
from django.conf import settings
from django.db import models


class AIWorkflowDraft(models.Model):
    class WorkflowType(models.TextChoices):
        SCHEDULE_PLAN = "schedule_plan", "单打排赛草案"
        LEAVE_REASSIGNMENT = "leave_reassignment", "请假调赛建议"

    class Status(models.TextChoices):
        PENDING = "pending", "待人工确认"
        APPLIED = "applied", "已确认生效"
        DISCARDED = "discarded", "已放弃或失效"

    workflow_type = models.CharField("草案类型", max_length=24, choices=WorkflowType.choices)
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
        related_name="workflow_drafts",
        verbose_name="目标赛事",
    )
    target_fixture = models.ForeignKey(
        "matches.Fixture",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="reassignment_drafts",
        verbose_name="目标场次",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="workflow_drafts",
        verbose_name="生成人",
    )
    engine_mode = models.CharField("生成方式", max_length=24, default="local_solver")
    summary = models.TextField("方案摘要")
    source_revision = models.CharField("生成时数据版本", max_length=64, blank=True, default="")
    interval_minutes = models.PositiveSmallIntegerField("场次间隔（分钟）", default=60)
    meta_json = models.JSONField("附加元数据", default=dict)
    proposals_json = models.JSONField("候选方案列表", default=list)
    created_at = models.DateTimeField("生成时间", auto_now_add=True)
    applied_at = models.DateTimeField("确认时间", null=True, blank=True)

    class Meta:
        verbose_name = "排赛与调赛草案"
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.get_workflow_type_display()} #{self.pk}"


class AIAssistantLog(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="assistant_logs",
        verbose_name="提问用户",
    )
    endpoint = models.CharField("入口标识", max_length=32, db_index=True)
    prompt_preview = models.CharField("提问摘要", max_length=200)
    response_text = models.TextField("回答摘要", blank=True, default="")
    tools_used = models.CharField("本地查询范围", max_length=160, blank=True, default="")
    engine_mode = models.CharField("结果来源", max_length=24, default="local_query")
    blocked_reason = models.CharField("拦截原因", max_length=60, blank=True, default="")
    created_at = models.DateTimeField("请求时间", auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "赛事助手记录"
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.endpoint} #{self.pk}"
