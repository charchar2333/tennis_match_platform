"""赛事公告表单。主责：周启泰。对应 UC-06、SEC-REQ-03。"""
from django import forms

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
    body = forms.CharField(
        label="公告正文",
        max_length=BODY_LIMIT,
        widget=forms.Textarea(
            attrs={
                "rows": 10,
                "placeholder": f"请输入 1–{BODY_LIMIT} 字的公告正文",
                "maxlength": str(BODY_LIMIT),
            },
        ),
        error_messages={
            "required": "请填写公告正文",
            "max_length": f"公告正文不能超过 {BODY_LIMIT} 字",
        },
    )
