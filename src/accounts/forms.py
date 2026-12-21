"""修改口令表单。主责：李哲。对应 UC-02、SEC-REQ-05。"""
from django import forms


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
