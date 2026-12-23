"""网球社指南资料模型。主责：周启泰。对应 UC-17、SEC-REQ-03。"""
from django.conf import settings
from django.db import models


class GuideCategory(models.TextChoices):
    CLUB = "club", "社团介绍"
    RULES = "rules", "网球单打规则"
    COURTS = "courts", "场地使用说明"
    EQUIPMENT = "equipment", "装备说明"


class GuideEntry(models.Model):
    category = models.CharField("指南栏目", max_length=16, choices=GuideCategory.choices, db_index=True)
    title = models.CharField("资料标题", max_length=80)
    content = models.TextField("资料内容")
    source_note = models.CharField("资料来源", max_length=120, blank=True, default="")
    verified_date = models.DateField("核实日期", null=True, blank=True)
    is_verified = models.BooleanField("资料已核实可公开", default=False, db_index=True)
    open_hours = models.CharField("开放时间", max_length=120, blank=True, default="")
    contact_info = models.CharField("联系人与方式", max_length=120, blank=True, default="")
    contact_verified = models.BooleanField("开放时间与联系人已核实", default=False)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="guide_entries",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "网球社指南"
        ordering = ["category", "-verified_date", "-pk"]

    def __str__(self):
        return f"[{self.get_category_display()}] {self.title}"

    @property
    def public_open_hours(self):
        return self.open_hours if (self.is_verified and self.contact_verified) else ""

    @property
    def public_contact_info(self):
        return self.contact_info if (self.is_verified and self.contact_verified) else ""
