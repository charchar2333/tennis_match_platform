from django import forms
from django.contrib.auth.forms import UsernameField
from django.contrib.auth.validators import UnicodeUsernameValidator

from org.models import Role, WorkGroup


class WorkGroupForm(forms.Form):
    name = forms.CharField(label="工作组名称", max_length=40)


class MemberForm(forms.Form):
    username = UsernameField(label="账号", max_length=150, validators=[UnicodeUsernameValidator()])
    first_name = forms.CharField(label="姓名", max_length=150, required=False)
    work_group = forms.ModelChoiceField(label="工作组", queryset=WorkGroup.objects.order_by("name"))

    def clean_work_group(self):
        if hasattr(self.data, "getlist") and len(self.data.getlist(self.add_prefix("work_group"))) > 1:
            raise forms.ValidationError("请选择一个工作组。")
        return self.cleaned_data["work_group"]


class MemberCreateForm(MemberForm):
    role = forms.ChoiceField(label="角色", choices=Role.choices, initial=Role.PLAYER)
    password = forms.CharField(
        label="初始口令", strip=False, widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        help_text="至少八位，包含字母和数字。",
    )
    password_confirm = forms.CharField(
        label="再次输入初始口令", strip=False, widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def clean_password_confirm(self):
        confirmation = self.cleaned_data["password_confirm"]
        if "password" in self.cleaned_data and confirmation != self.cleaned_data["password"]:
            raise forms.ValidationError("两次输入的初始口令不一致。")
        return confirmation


class MemberEditForm(MemberForm):
    is_active = forms.BooleanField(label="启用账号", required=False)
    original_group = forms.IntegerField(min_value=0, widget=forms.HiddenInput)


class MemberRoleForm(forms.Form):
    new_role = forms.ChoiceField(label="新角色", choices=Role.choices)
    original_role = forms.ChoiceField(choices=Role.choices, widget=forms.HiddenInput)
