"""网球赛事助手与排赛/调赛建议表单。主责：周启泰。对应 UC-18~20。"""
from django import forms


class ScheduleWorkflowForm(forms.Form):
    PAIRING_CHOICES = (
        ("round_robin", "单循环（每份草案最多 12 场，超出分批提示）"),
        ("single_round", "单轮配对（奇数报名人数自动提示轮空）"),
    )

    pairing_mode = forms.ChoiceField(
        label="网球单打编排模式",
        choices=PAIRING_CHOICES,
        initial="round_robin",
    )
    start_time = forms.DateTimeField(
        label="首场开赛时间（北京时间）",
        widget=forms.DateTimeInput(
            format="%Y-%m-%dT%H:%M:%S",
            attrs={"type": "datetime-local", "step": 1},
        ),
    )
    courts_text = forms.CharField(
        label="已核实可用网球场（逗号或换行分隔，1–8 片）",
        max_length=320,
        initial="一号场, 二号场",
        widget=forms.TextInput(attrs={"placeholder": "如：东区一号场, 东区二号场"}),
    )
    interval_minutes = forms.IntegerField(
        label="每场间隔（15–240 分钟）",
        min_value=15,
        max_value=240,
        initial=60,
    )
    assign_referees = forms.BooleanField(
        label="均衡预分配当前时段空闲裁判（不勾选则留空待认领）",
        required=False,
        initial=True,
    )


class ReassignmentWorkflowForm(forms.Form):
    allow_player_substitute = forms.BooleanField(
        label="本赛事规程允许在选手请假时由已报名且无冲突的选手替补（默认优先提供改期方案）",
        required=False,
        initial=True,
    )


class AssistantChatForm(forms.Form):
    question = forms.CharField(
        label="咨询校网球社赛事助手（1–500 字）",
        max_length=500,
        widget=forms.Textarea(
            attrs={
                "rows": 3,
                "maxlength": "500",
                "placeholder": "可咨询网球单打规则、球拍装备与场地说明、当前开放报名赛事、我的下一场比赛/执裁安排、本人请假进度，或在本地起草请假说明…",
            }
        ),
    )
