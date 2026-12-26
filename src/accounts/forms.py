"""选手注册与修改口令表单。"""
from django import forms
from django.contrib.auth.forms import UserCreationForm

from org.models import User


class PlayerRegistrationForm(UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].widget.attrs.update({
            "autocomplete": "username", "autocapitalize": "none", "placeholder": "请设置用户名",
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
