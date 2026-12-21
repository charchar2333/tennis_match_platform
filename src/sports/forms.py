"""运动百科与社团专栏表单。"""
from django import forms

from org.models import WorkGroup
from sports.models import ALLOWED_ICON_NAMES, SportProfile


class SportProfileStaffForm(forms.Form):
    """归属社团工作人员编辑表单：不包含 slug、club_group 和 sort_order。"""

    name = forms.CharField(label="运动名称", max_length=40)
    english_name = forms.CharField(label="英文副标", max_length=40, required=False)
    icon_name = forms.ChoiceField(label="展示图标", choices=ALLOWED_ICON_NAMES, initial="racket")
    difficulty = forms.ChoiceField(
        label="上手难度",
        choices=SportProfile.Difficulty.choices,
        initial=SportProfile.Difficulty.ALL,
    )
    tagline = forms.CharField(label="一句话导览", max_length=100)
    campus_venues = forms.CharField(label="校内场地分布", max_length=160)
    overview = forms.CharField(
        label="运动简介",
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 4}),
    )
    rules_summary = forms.CharField(
        label="核心计分规则",
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 4}),
    )
    equipment_guide = forms.CharField(
        label="新手装备指南",
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 4}),
    )
    club_intro = forms.CharField(
        label="社团活动与纳新介绍",
        max_length=1500,
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class SportProfileManageForm(SportProfileStaffForm):
    """管理员表单：额外允许配置归属社团、排序权重，创建时支持指定 slug。"""

    slug = forms.SlugField(
        label="项目标识（URL Slug）",
        max_length=24,
        help_text="仅限小写字母、数字和连字符，如 squash、volleyball",
    )
    club_group = forms.ModelChoiceField(
        label="归属校园社团（工作组）",
        queryset=WorkGroup.objects.none(),
        required=False,
        empty_label="暂不绑定社团",
    )
    sort_order = forms.IntegerField(label="门户排序权重", min_value=0, max_value=999, initial=10)

    def __init__(self, *args, is_edit=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["club_group"].queryset = WorkGroup.objects.order_by("name")
        if is_edit:
            self.fields.pop("slug", None)
        else:
            ordered = ["slug", "name", "english_name", "icon_name", "difficulty", "sort_order",
                       "club_group", "tagline", "campus_venues", "overview", "rules_summary",
                       "equipment_guide", "club_intro"]
            self.order_fields(ordered)
