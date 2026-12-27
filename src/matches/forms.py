from django import forms

from matches.models import Registration, Tournament
from org.models import Role, User


def local_datetime(label):
    return forms.DateTimeField(
        label=label,
        widget=forms.DateTimeInput(
            format="%Y-%m-%dT%H:%M:%S",
            attrs={"type": "datetime-local", "step": 1},
        ),
    )


class TournamentForm(forms.Form):
    name = forms.CharField(
        label="网球单打赛事名称",
        max_length=80,
        widget=forms.TextInput(attrs={"placeholder": "如：校网球社秋季单打积分赛", "maxlength": "80"}),
    )
    event_type = forms.ChoiceField(
        label="比赛项目",
        choices=Tournament.EventType.choices,
        initial=Tournament.EventType.SINGLES,
        required=False,
        widget=forms.HiddenInput,
    )
    format_note = forms.CharField(
        label="赛制说明（可选，80 字内）",
        max_length=80,
        required=False,
        widget=forms.TextInput(
            attrs={"placeholder": "如：一盘 6 局平局决胜（6–6 抢七），无占先或传统占先制", "maxlength": "80"}
        ),
    )
    signup_start = local_datetime("报名开始")
    signup_end = local_datetime("报名截止")

    def clean_event_type(self):
        return self.cleaned_data.get("event_type") or Tournament.EventType.SINGLES


class TournamentEditForm(TournamentForm):
    revision = forms.CharField(widget=forms.HiddenInput)


class FixtureForm(forms.Form):
    player_a = forms.ModelChoiceField(label="选手一", queryset=User.objects.none(), empty_label="请选择")
    player_b = forms.ModelChoiceField(label="选手二", queryset=User.objects.none(), empty_label="请选择")
    referee = forms.ModelChoiceField(
        label="主裁",
        queryset=User.objects.none(),
        required=False,
        empty_label="空缺，发布后可认领",
    )
    scheduled_at = local_datetime("比赛时间")
    court = forms.CharField(
        label="网球场地",
        max_length=40,
        widget=forms.TextInput(attrs={"placeholder": "如：东区网球一号场", "maxlength": "40"}),
    )
    interval_minutes = forms.IntegerField(
        label="场次保护间隔（分钟，可选，0 或 15–240）",
        required=False,
        min_value=0,
        max_value=240,
    )
    revision = forms.CharField(widget=forms.HiddenInput, max_length=64, required=False)

    def __init__(self, tournament, *args, **kwargs):
        super().__init__(*args, **kwargs)
        registrations = Registration.objects.filter(tournament=tournament).values("player_id")
        players = User.objects.filter(pk__in=registrations, role=Role.PLAYER, is_active=True)
        self.fields["player_a"].queryset = players.order_by("username")
        self.fields["player_b"].queryset = players.order_by("username")
        referees = User.objects.filter(role=Role.REFEREE, is_active=True)
        self.fields["referee"].queryset = referees.order_by("username")

    def clean_interval_minutes(self):
        value = self.cleaned_data.get("interval_minutes")
        if value is None:
            return None
        if value != 0 and (value < 15 or value > 240):
            raise forms.ValidationError("场次间隔须为 0（仅限制同刻冲突）或 15 至 240 分钟。")
        return value


class ResultForm(forms.Form):
    revision = forms.CharField(widget=forms.HiddenInput, max_length=64, required=False)
    winner_id = forms.ModelChoiceField(label="胜者", queryset=User.objects.none(), empty_label="请选择胜者")
    loser_id = forms.ModelChoiceField(label="负者", queryset=User.objects.none(), empty_label="请选择负者")
    score_summary = forms.CharField(
        label="比分（可选，60 字内）",
        max_length=60,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "如：6–4, 6–3 或 6–4, 4–6, 7–6(5)", "maxlength": "60"}),
    )

    def __init__(self, fixture, *args, **kwargs):
        super().__init__(*args, **kwargs)
        players = User.objects.filter(pk__in=(fixture.player_a_id, fixture.player_b_id)).order_by("username")
        self.fields["winner_id"].queryset = players
        self.fields["loser_id"].queryset = players
