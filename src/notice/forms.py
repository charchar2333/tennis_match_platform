"""赛事公告表单。主责：周启泰。对应 UC-06、SEC-REQ-03。"""
from django import forms

from matches.models import Tournament
from notice.services import BODY_LIMIT, TITLE_LIMIT


class AnnouncementForm(forms.Form):
    title = forms.CharField(
        label="公告标题",
        max_length=TITLE_LIMIT,
        widget=forms.TextInput(
            attrs={"placeholder": f"请输入 1–{TITLE_LIMIT} 字的公告标题", "maxlength": str(TITLE_LIMIT)},
        ),
        error_messages={
            "required": "请填写公告标题",
            "max_length": f"公告标题不能超过 {TITLE_LIMIT} 字",
        },
    )
    tournament = forms.ModelChoiceField(
        label="对应赛事（可选）",
        queryset=Tournament.objects.none(),
        required=False,
        empty_label="网球社通用通知（不限单项赛事）",
        error_messages={
            "invalid_choice": "关联赛事无效，请选择已发布的网球单打赛事",
        },
    )
    body = forms.CharField(
        label="公告正文",
        max_length=BODY_LIMIT,
        widget=forms.Textarea(
            attrs={
                "rows": 8,
                "placeholder": f"请填写经核实的网球赛事时间、场地或规程通知（1–{BODY_LIMIT} 字）",
                "maxlength": str(BODY_LIMIT),
            },
        ),
        error_messages={
            "required": "请填写公告正文",
            "max_length": f"公告正文不能超过 {BODY_LIMIT} 字",
        },
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["tournament"].queryset = Tournament.objects.filter(published=True).order_by("-pk")
