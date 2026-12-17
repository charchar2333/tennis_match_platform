"""AI 工作流配置与助手对话表单。"""
from django import forms


class ScheduleWorkflowForm(forms.Form):
    PAIRING_CHOICES = (
        ("round_robin", "单循环（最多 12 场）"),
        ("single_round", "首轮两两配对"),
    )

    start_time = forms.DateTimeField(
        label="首个场次开始时间（北京时间）",
        widget=forms.DateTimeInput(
            format="%Y-%m-%dT%H:%M:%S",
            attrs={"type": "datetime-local", "step": 1},
        ),
    )
    interval_minutes = forms.IntegerField(
        label="每场间隔（分钟）",
        min_value=15,
        max_value=240,
        initial=60,
    )
    courts_text = forms.CharField(
        label="可用场地列表（逗号或换行分隔，最多 8 片）",
        max_length=320,
        initial="一号场, 二号场",
        widget=forms.TextInput(attrs={"placeholder": "如：一号场, 二号场, 三号场"}),
    )
    pairing_mode = forms.ChoiceField(
        label="对阵编排策略",
        choices=PAIRING_CHOICES,
        initial="round_robin",
    )
    assign_referees = forms.BooleanField(
        label="自动均衡预分配空闲活跃主裁",
        required=False,
        initial=True,
    )


class AssistantChatForm(forms.Form):
    question = forms.CharField(
        label="向校园体育 AI 助手提问",
        max_length=500,
        widget=forms.Textarea(
            attrs={
                "rows": 3,
                "placeholder": "可询问运动规则与装备、当前开放报名的赛事、本人近期赛程/执裁安排，或起草请假说明文案…",
            }
        ),
    )
