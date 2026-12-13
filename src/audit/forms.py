from django import forms


class AuditLogFilter(forms.Form):
    start = forms.DateField(
        label="起始日期",
        required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    end = forms.DateField(
        label="结束日期",
        required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    actor = forms.CharField(label="操作者账号", max_length=150, required=False)
    action = forms.ChoiceField(label="操作类型", required=False)

    def clean(self):
        filters = super().clean()
        start = filters.get("start")
        end = filters.get("end")
        if start and end and end < start:
            self.add_error("end", "结束日期必须等于或晚于起始日期。")
        return filters
