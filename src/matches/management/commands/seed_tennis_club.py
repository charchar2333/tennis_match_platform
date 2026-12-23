"""按《网球社版本交接清单》第 4 节准备完整虚构验收样本：
两组管理人员、工作人员、四名选手、两名裁判、两片网球场、两项网球单打赛事、已核实指南与赛事公告。
"""
from datetime import date, timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from guide.models import GuideCategory, GuideEntry
from matches.management.commands.seed_demo import DEFAULT_TENNIS_GUIDES
from matches.models import Fixture, Registration, Tournament
from notice.models import Announcement, AnnouncementStatus
from org.models import Role, User, WorkGroup


class Command(BaseCommand):
    help = "Create fictional two-group tennis club singles acceptance dataset (Checklist Section 4)."

    def add_arguments(self, parser):
        parser.add_argument("--password-file", type=str, required=True)

    def handle(self, *args, **options):
        if not settings.DEBUG or settings.SETTINGS_MODULE != "config.settings":
            raise CommandError("请在独立演示数据库中使用 config.settings 和 DJANGO_DEBUG=true")
        password = Path(options["password_file"]).read_text(encoding="utf-8-sig").rstrip("\r\n")
        validate_password(password)

        with transaction.atomic():
            group_a, _ = WorkGroup.objects.get_or_create(name="网球社竞赛一组")
            group_b, _ = WorkGroup.objects.get_or_create(name="网球社裁判二组")
            specs = (
                ("club_manager_a", Role.MANAGER, group_a),
                ("club_manager_b", Role.MANAGER, group_b),
                ("club_staff", Role.STAFF, group_a),
                ("tennis_player_1", Role.PLAYER, group_a),
                ("tennis_player_2", Role.PLAYER, group_a),
                ("tennis_player_3", Role.PLAYER, group_b),
                ("tennis_player_4", Role.PLAYER, group_b),
                ("tennis_ref_1", Role.REFEREE, group_a),
                ("tennis_ref_2", Role.REFEREE, group_b),
            )
            users = {}
            for username, role, grp in specs:
                if User.objects.filter(username=username).exists():
                    raise CommandError(f"账号 {username} 已存在，请使用空白演示库")
                users[username] = User.objects.create_user(
                    username, password=password, role=role, work_group=grp
                )

            now = timezone.now().replace(second=0, microsecond=0)
            today = date.today()
            staff = users["club_staff"]

            for category, title, content, source in DEFAULT_TENNIS_GUIDES:
                GuideEntry.objects.create(
                    category=category,
                    title=title,
                    content=content,
                    source_note=source,
                    verified_date=today,
                    is_verified=True,
                    open_hours="每日 14:00–21:00（虚构待核实样本）" if category == GuideCategory.COURTS else "",
                    contact_info="虚构值班联络员" if category == GuideCategory.COURTS else "",
                    contact_verified=False,
                    updated_by=staff,
                )

            open_event = Tournament.objects.create(
                name="网球社秋季单打循环赛（样本）",
                format_note="一盘 6 局平局决胜（6–6 抢七），允许规程内替补",
                signup_start=now - timedelta(hours=4),
                signup_end=now + timedelta(days=3),
                published=True,
            )
            second_event = Tournament.objects.create(
                name="网球社新生单打交流赛（样本）",
                format_note="一盘 6 局无占先金球制",
                signup_start=now - timedelta(hours=2),
                signup_end=now + timedelta(days=5),
                published=True,
            )
            for p_key in ("tennis_player_1", "tennis_player_2", "tennis_player_3", "tennis_player_4"):
                Registration.objects.create(tournament=open_event, player=users[p_key])
            for p_key in ("tennis_player_1", "tennis_player_2"):
                Registration.objects.create(tournament=second_event, player=users[p_key])

            Fixture.objects.create(
                tournament=open_event,
                player_a=users["tennis_player_1"],
                player_b=users["tennis_player_2"],
                referee=users["tennis_ref_1"],
                court="东区网球一号场",
                scheduled_at=now + timedelta(days=1, hours=2),
                interval_minutes=60,
                schedule_published=True,
            )
            Fixture.objects.create(
                tournament=open_event,
                player_a=users["tennis_player_3"],
                player_b=users["tennis_player_4"],
                referee=None,
                court="东区网球二号场",
                scheduled_at=now + timedelta(days=1, hours=2),
                interval_minutes=60,
                schedule_published=True,
            )

            Announcement.objects.create(
                title="秋季单打循环赛开赛与签到须知（虚构样本）",
                body="请已报名选手按赛程提前 10 分钟到达东区网球一号场、二号场签到，遇雨顺延通知将在此更新。",
                tournament=open_event,
                status=AnnouncementStatus.PUBLISHED,
                author=staff,
                updated_by=staff,
                published_at=now,
            )

        self.stdout.write(
            self.style.SUCCESS("已初始化网球社双工作组单打验收样本：" + ", ".join(users))
        )
