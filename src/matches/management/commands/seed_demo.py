from datetime import date
from pathlib import Path

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from guide.models import GuideCategory, GuideEntry
from org.models import Role, User, WorkGroup


DEFAULT_TENNIS_GUIDES = (
    (
        GuideCategory.CLUB,
        "校网球社单打办赛简介",
        "校网球社面向全校网球爱好者组织学期单打积分赛与新老生交流赛。平台用于统一报名、排赛、裁判认领、请假协调与赛果公示。",
        "校网球社虚构演示样本规程",
    ),
    (
        GuideCategory.RULES,
        "网球单打通用计分与平局决胜说明",
        "单打每局按 15–30–40–局分计分。常规比赛采用一盘 6 局制，局分 6–6 时进行 7 分制平局决胜（抢七，需净胜 2 分）。若单项赛事采用无占先（金球）或三盘两胜制，以该赛事详情页赛制说明为准。",
        "校网球社单打竞赛规则样本",
    ),
    (
        GuideCategory.COURTS,
        "校内网球单打比赛场地使用规范",
        "比赛期间请穿无痕网球鞋入场，开赛前 10 分钟到场签到热身。场地生成排赛建议不代表已完成线下预约，实际使用前须由工作人员线下落实球场。",
        "校网球社场地管理样本说明",
    ),
    (
        GuideCategory.EQUIPMENT,
        "网球单打参赛装备准备建议",
        "参赛选手需自备网球拍（建议拍面 98–105 平方英寸、穿线磅数 48–55 磅）及专业硬地网球鞋；正式比赛用球由赛事工作人员现场统一提供。",
        "校网球社新手参赛装备样本指南",
    ),
)


class Command(BaseCommand):
    help = "Create role accounts and verified fictional tennis guide entries in a disposable local database."

    def add_arguments(self, parser):
        parser.add_argument("--password-file", type=str, required=True)

    def handle(self, *args, **options):
        if not settings.DEBUG or settings.SETTINGS_MODULE != "config.settings":
            raise CommandError("请在独立演示数据库中使用 config.settings 和 DJANGO_DEBUG=true")
        password = Path(options["password_file"]).read_text(encoding="utf-8-sig").rstrip("\r\n")
        validate_password(password)
        accounts = {
            "demo_manager": Role.MANAGER,
            "demo_staff": Role.STAFF,
            "demo_player_a": Role.PLAYER,
            "demo_player_b": Role.PLAYER,
            "demo_player_c": Role.PLAYER,
            "demo_ref_a": Role.REFEREE,
            "demo_ref_b": Role.REFEREE,
        }
        with transaction.atomic():
            group, _ = WorkGroup.objects.get_or_create(name="网球演示组")
            created_users = {}
            for username, role in accounts.items():
                if User.objects.filter(username=username).exists():
                    raise CommandError(f"账号 {username} 已存在，请使用新的演示数据库")
                created_users[username] = User.objects.create_user(
                    username, password=password, role=role, work_group=group
                )
            staff = created_users["demo_staff"]
            today = date.today()
            for category, title, content, source in DEFAULT_TENNIS_GUIDES:
                GuideEntry.objects.create(
                    category=category,
                    title=title,
                    content=content,
                    source_note=source,
                    verified_date=today,
                    is_verified=True,
                    updated_by=staff,
                )
        self.stdout.write(self.style.SUCCESS("已创建网球社演示账号与核实指南样本：" + ", ".join(accounts)))
