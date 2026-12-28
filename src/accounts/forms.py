"""选手注册与修改口令表单。"""
from django import forms
from django.contrib.auth.forms import UserCreationForm

from org.models import User


class CampusEmailField(forms.EmailField):
    def clean(self, value):
        email = super().clean(value).lower()
        if email.count("@") != 1 or email.split("@")[1] not in {"sjtu.edu.cn", "alumni.sjtu.edu.cn"}:
            raise forms.ValidationError("仅支持 @sjtu.edu.cn 和 @alumni.sjtu.edu.cn 邮箱。")
        return email


class SendCodeForm(forms.Form):
    email = CampusEmailField(max_length=150)


class PlayerRegistrationForm(UserCreationForm):
    email = CampusEmailField(label="校园邮箱", max_length=150, widget=forms.EmailInput(attrs={
        "autocomplete": "email", "placeholder": "请输入完整的校园邮箱",
    }))
    code = forms.RegexField(
        label="邮箱验证码", regex=r"^[0-9]{6}$", max_length=6,
        widget=forms.PasswordInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code",
                                          "placeholder": "请输入 6 位验证码"}),
        error_messages={"invalid": "请输入 6 位数字验证码。"},
    )
    field_order = ("email", "code", "username", "password1", "password2")

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("email", "username")

    def clean_username(self):
        if "@" in self.cleaned_data["username"]:
            raise forms.ValidationError("公开昵称不能包含 @，请勿使用邮箱作为昵称。")
        return super().clean_username()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].label = "选手昵称"
        self.fields["username"].widget.attrs.update({
            "autocomplete": "nickname", "autocapitalize": "none", "placeholder": "用于赛程与积分榜展示",
        })
        self.fields["password1"].label = "口令"
        self.fields["password2"].label = "确认口令"
        self.fields["password1"].widget.attrs["placeholder"] = "请设置口令"
        self.fields["password2"].help_text = ""
        self.fields["password2"].widget.attrs["placeholder"] = "请再次输入口令"


class PasswordChangeForm(forms.Form):
    old_password = forms.CharField(
        label="当前口令",
        strip=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={"autocomplete": "current-password", "placeholder": "请输入当前口令"},
        ),
        error_messages={"required": "请输入当前口令"},
    )
    new_password = forms.CharField(
        label="新口令",
        strip=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={"autocomplete": "new-password", "placeholder": "至少 8 位，同时包含字母和数字"},
        ),
        error_messages={"required": "请输入新口令"},
    )
    confirm_password = forms.CharField(
        label="确认新口令",
        strip=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={"autocomplete": "new-password", "placeholder": "请再次输入新口令"},
        ),
        error_messages={"required": "请再次输入新口令"},
    )
