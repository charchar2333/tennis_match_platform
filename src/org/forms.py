"""工作组与人员档案表单。主责：曾子恒。对应 UC-03、UC-04。"""
from django import forms

from org.models import Role, WorkGroup
from org.services import USERNAME_LIMIT, WORKGROUP_NAME_LIMIT


class WorkGroupForm(forms.Form):
    name = forms.CharField(
        label="工作组名称",
        max_length=WORKGROUP_NAME_LIMIT,
        widget=forms.TextInput(
            attrs={
                "placeholder": f"请输入 1–{WORKGROUP_NAME_LIMIT} 字的工作组名称",
                "maxlength": str(WORKGROUP_NAME_LIMIT),
            },
        ),
        error_messages={
            "required": "请输入工作组名称",
            "max_length": f"工作组名称不能超过 {WORKGROUP_NAME_LIMIT} 字",
        },
    )


class MemberCreateForm(forms.Form):
    username = forms.CharField(
        label="用户名",
        max_length=USERNAME_LIMIT,
        widget=forms.TextInput(
            attrs={
                "placeholder": "请输入唯一用户名",
                "autocomplete": "off",
                "autocapitalize": "none",
                "maxlength": str(USERNAME_LIMIT),
            },
        ),
        error_messages={
            "required": "请输入用户名",
            "max_length": f"用户名不能超过 {USERNAME_LIMIT} 个字符",
        },
    )
    work_group = forms.ModelChoiceField(
        label="所属工作组",
        queryset=WorkGroup.objects.none(),
        empty_label="请选择工作组",
        error_messages={
            "required": "请为人员指定一个有效工作组",
            "invalid_choice": "请选择有效的工作组",
        },
    )
    role = forms.ChoiceField(
        label="角色",
        choices=Role.choices,
        initial=Role.PLAYER,
        error_messages={
            "required": "请选择角色",
            "invalid_choice": "角色不在四档之内",
        },
    )
    password = forms.CharField(
        label="初始口令",
        strip=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={
                "autocomplete": "new-password",
                "placeholder": "至少 8 位，同时包含字母和数字",
            },
        ),
        error_messages={"required": "请设置初始口令"},
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["work_group"].queryset = WorkGroup.objects.order_by("name", "pk")


class MemberUpdateForm(forms.Form):
    username = forms.CharField(
        label="用户名",
        max_length=USERNAME_LIMIT,
        widget=forms.TextInput(
            attrs={
                "placeholder": "请输入唯一用户名",
                "autocomplete": "off",
                "autocapitalize": "none",
                "maxlength": str(USERNAME_LIMIT),
            },
        ),
        error_messages={
            "required": "请输入用户名",
            "max_length": f"用户名不能超过 {USERNAME_LIMIT} 个字符",
        },
    )
    work_group = forms.ModelChoiceField(
        label="所属工作组",
        queryset=WorkGroup.objects.none(),
        empty_label="请选择工作组",
        error_messages={
            "required": "请为人员指定一个有效工作组",
            "invalid_choice": "请选择有效的工作组",
        },
    )
    role = forms.ChoiceField(
        label="角色",
        choices=Role.choices,
        error_messages={
            "required": "请选择角色",
            "invalid_choice": "角色不在四档之内",
        },
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["work_group"].queryset = WorkGroup.objects.order_by("name", "pk")
