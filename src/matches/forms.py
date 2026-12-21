from django import forms

from matches.models import Registration, Tournament
from org.models import Role, User


def local_datetime(label):
    return forms.DateTimeField(
        label=label,
        widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M:%S", attrs={"type": "datetime-local", "step": 1}),
    )


class TournamentForm(forms.Form):
    name = forms.CharField(label="赛事名称", max_length=80)
    sport = forms.ChoiceField(label="运动项目", choices=(), required=False, initial="tennis")
    event_type = forms.ChoiceField(
        label="项目", choices=Tournament.EventType.choices, initial=Tournament.EventType.SINGLES,
    )
    format_note = forms.CharField(
        label="赛制说明（可选）",
        max_length=80,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "如：一盘6局决胜，6-6抢七 / 21分制三局两胜"}),
    )
    signup_start = local_datetime("报名开始")
    signup_end = local_datetime("报名截止")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from sports.models import SportProfile

        choices = list(SportProfile.objects.order_by("sort_order", "pk").values_list("slug", "name"))
        if not choices:
            choices = [("tennis", "网球")]
        self.fields["sport"].choices = choices

    def clean_sport(self):
        return (self.cleaned_data.get("sport") or "tennis").strip().lower()


class FixtureForm(forms.Form):
    player_a = forms.ModelChoiceField(label="选手一", queryset=User.objects.none(), empty_label="请选择")
    player_b = forms.ModelChoiceField(label="选手二", queryset=User.objects.none(), empty_label="请选择")
    referee = forms.ModelChoiceField(
        label="主裁", queryset=User.objects.none(), required=False, empty_label="空缺，发布后可认领",
    )
    scheduled_at = local_datetime("比赛时间")
    court = forms.CharField(label="场地", max_length=40)
    revision = forms.CharField(widget=forms.HiddenInput, max_length=64, required=False)

    def __init__(self, tournament, *args, **kwargs):
        super().__init__(*args, **kwargs)
        registrations = Registration.objects.filter(tournament=tournament).values("player_id")
        players = User.objects.filter(pk__in=registrations, role=Role.PLAYER, is_active=True)
        self.fields["player_a"].queryset = players.order_by("username")
        self.fields["player_b"].queryset = players.order_by("username")
        referees = User.objects.filter(role=Role.REFEREE, is_active=True)
        self.fields["referee"].queryset = referees.order_by("username")


class ResultForm(forms.Form):
    revision = forms.CharField(widget=forms.HiddenInput, max_length=64, required=False)
    winner_id = forms.ModelChoiceField(label="胜者", queryset=User.objects.none(), empty_label="请选择胜者")
    loser_id = forms.ModelChoiceField(label="负者", queryset=User.objects.none(), empty_label="请选择负者")
    score_summary = forms.CharField(
        label="比分详情（可选）",
        max_length=60,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "如：6-4, 6-3 或 21-18, 21-15"}),
    )

    def __init__(self, fixture, *args, **kwargs):
        super().__init__(*args, **kwargs)
        players = User.objects.filter(pk__in=(fixture.player_a_id, fixture.player_b_id)).order_by("username")
        self.fields["winner_id"].queryset = players
        self.fields["loser_id"].queryset = players
