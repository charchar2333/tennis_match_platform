"""网球社指南表单。主责：周启泰。对应 UC-17。"""
from django import forms

from guide.models import GuideCategory
from guide.services import CONTENT_LIMIT, META_LIMIT, TITLE_LIMIT


class GuideEntryForm(forms.Form):
    category = forms.ChoiceField(label="指南栏目", choices=GuideCategory.choices)
    title = forms.CharField(
        label="资料标题",
        max_length=TITLE_LIMIT,
        widget=forms.TextInput(attrs={"placeholder": "如：校内东区网球场单打比赛场地说明", "maxlength": str(TITLE_LIMIT)}),
    )
    content = forms.CharField(
        label="资料正文",
        max_length=CONTENT_LIMIT,
        widget=forms.Textarea(
            attrs={
                "rows": 7,
                "placeholder": "请录入经校网球社核实的介绍、单打规则、球场使用规范或装备建议",
                "maxlength": str(CONTENT_LIMIT),
            }
        ),
    )
    source_note = forms.CharField(
        label="资料来源（公开展示必填）",
        max_length=META_LIMIT,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "如：校网球社 2026 单打办赛规程 / 体育部场地通知"}),
    )
    verified_date = forms.DateField(
        label="核实日期（公开展示必填）",
        required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    is_verified = forms.BooleanField(
        label="资料已与网球社核实，允许向全体用户公开展示",
        required=False,
    )
    open_hours = forms.CharField(
        label="球场或社团开放时间（可选，未核实前不会对外展示）",
        max_length=META_LIMIT,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "如：周一至周日 08:00–21:30"}),
    )
    contact_info = forms.CharField(
        label="联系人及联络方式（可选，未核实前不会对外展示）",
        max_length=META_LIMIT,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "如：网球社赛事联络组（社团值班室）"}),
    )
    contact_verified = forms.BooleanField(
        label="上述开放时间与联系人均已核实，允许对外展示",
        required=False,
    )
