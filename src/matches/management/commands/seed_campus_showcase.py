"""独立校园综合体育多运动演示数据初始化命令（不修改原 seed_demo.py）。"""
from datetime import timedelta
from pathlib import Path
import secrets

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from leave.models import LeaveRequest, LeaveStatus
from matches.models import Fixture, Registration, Tournament
from notice.models import Announcement, AnnouncementStatus
from org.models import Role, User, WorkGroup
from sports.models import SportProfile


class Command(BaseCommand):
    help = "Initialize a rich multi-sport campus showcase database (clubs, sports, events, scores, leave)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--password-file",
            type=str,
            required=False,
            help="Optional file containing demo account password; if omitted a random strong password is generated.",
        )

    def handle(self, *args, **options):
        if not settings.DEBUG or settings.SETTINGS_MODULE != "config.settings":
            raise CommandError("请在独立演示数据库中使用 config.settings 和 DJANGO_DEBUG=true")

        password_file = options.get("password_file")
        if password_file:
            password = Path(password_file).read_text(encoding="utf-8-sig").rstrip("\r\n")
            validate_password(password)
        else:
            password = "Show1" + secrets.token_urlsafe(12)

        now = timezone.now().replace(minute=0, second=0, microsecond=0)

        with transaction.atomic():
            clubs = {
                "tennis": WorkGroup.objects.get_or_create(name="校网球协会")[0],
                "badminton": WorkGroup.objects.get_or_create(name="校羽毛球社")[0],
                "table-tennis": WorkGroup.objects.get_or_create(name="校乒乓球协会")[0],
                "pickleball": WorkGroup.objects.get_or_create(name="校匹克球社")[0],
                "basketball-1v1": WorkGroup.objects.get_or_create(name="校篮球协会")[0],
            }
            for slug, club in clubs.items():
                SportProfile.objects.filter(slug=slug).update(club_group=club)

            user_specs = [
                ("campus_manager", Role.MANAGER, clubs["tennis"]),
                ("tennis_staff", Role.STAFF, clubs["tennis"]),
                ("badminton_staff", Role.STAFF, clubs["badminton"]),
                ("pickle_staff", Role.STAFF, clubs["pickleball"]),
                ("player_chen", Role.PLAYER, clubs["tennis"]),
                ("player_lin", Role.PLAYER, clubs["tennis"]),
                ("player_zhao", Role.PLAYER, clubs["badminton"]),
                ("player_wu", Role.PLAYER, clubs["pickleball"]),
                ("ref_sun", Role.REFEREE, clubs["tennis"]),
                ("ref_zhou", Role.REFEREE, clubs["badminton"]),
            ]
            users = {}
            for username, role, group in user_specs:
                user, created = User.objects.get_or_create(
                    username=username,
                    defaults={"role": role, "work_group": group},
                )
                if created:
                    user.set_password(password)
                    user.save()
                users[username] = user

            tennis_cup, _ = Tournament.objects.get_or_create(
                name="秋季校园网球单打公开赛",
                defaults={
                    "sport": "tennis",
                    "host_club": clubs["tennis"],
                    "format_note": "一盘 6 局决胜，6-6 抢七",
                    "signup_start": now - timedelta(days=2),
                    "signup_end": now + timedelta(days=5),
                    "published": True,
                },
            )
            badminton_cup, _ = Tournament.objects.get_or_create(
                name="羽林争霸校内羽毛球单打排位赛",
                defaults={
                    "sport": "badminton",
                    "host_club": clubs["badminton"],
                    "format_note": "21 分每球得分制，三局两胜",
                    "signup_start": now - timedelta(days=1),
                    "signup_end": now + timedelta(days=6),
                    "published": True,
                },
            )
            pickle_cup, _ = Tournament.objects.get_or_create(
                name="新生匹克球单打体验赛",
                defaults={
                    "sport": "pickleball",
                    "host_club": clubs["pickleball"],
                    "format_note": "11 分制，严格执行双跳与厨房区规则",
                    "signup_start": now + timedelta(days=1),
                    "signup_end": now + timedelta(days=8),
                    "published": True,
                },
            )
            tt_cup, _ = Tournament.objects.get_or_create(
                name="国球杯乒乓球院系单打赛",
                defaults={
                    "sport": "table-tennis",
                    "host_club": clubs["table-tennis"],
                    "format_note": "11 分五局三胜",
                    "signup_start": now - timedelta(days=1),
                    "signup_end": now + timedelta(days=4),
                    "published": True,
                },
            )

            for event in (tennis_cup, badminton_cup, tt_cup):
                for pname in ("player_chen", "player_lin", "player_zhao", "player_wu"):
                    Registration.objects.get_or_create(tournament=event, player=users[pname])

            fixture_done, _ = Fixture.objects.get_or_create(
                tournament=tennis_cup,
                player_a=users["player_chen"],
                player_b=users["player_lin"],
                defaults={
                    "referee": users["ref_sun"],
                    "court": "东区一号硬地场",
                    "scheduled_at": now - timedelta(hours=3),
                    "schedule_published": True,
                    "result_published": True,
                    "winner": users["player_chen"],
                    "score_summary": "6-4, 6-3",
                },
            )
            fixture_leave, _ = Fixture.objects.get_or_create(
                tournament=badminton_cup,
                player_a=users["player_zhao"],
                player_b=users["player_wu"],
                defaults={
                    "referee": users["ref_sun"],
                    "court": "体育馆 3 号羽球场",
                    "scheduled_at": timezone.localtime(now).replace(hour=14) + timedelta(days=1),
                    "schedule_published": True,
                    "result_published": False,
                },
            )
            LeaveRequest.objects.get_or_create(
                applicant=users["ref_sun"],
                fixture=fixture_leave,
                defaults={
                    "reason": "个人专业实验课时间冲突（隐私字段，调赛工作流不可见）",
                    "status": LeaveStatus.APPROVED,
                },
            )

            Announcement.objects.get_or_create(
                title="校园综合体育赛事平台二期上线：五大运动百科与 AI 助手开放使用",
                defaults={
                    "body": (
                        "本学期校园体育赛事平台已覆盖网球、羽毛球、乒乓球、匹克球与篮球单挑五大运动专栏，"
                        "欢迎同学们浏览规则与新手装备指南，并体验带安全护栏的 AI 赛事助手！"
                    ),
                    "status": AnnouncementStatus.PUBLISHED,
                    "author": users["campus_manager"],
                },
            )

        self.stdout.write(
            self.style.SUCCESS(
                f"校园综合体育演示数据初始化完成：5 大社团已绑定运动专栏，已创建 {len(users)} 个演示账号与 4 项多运动赛事。"
            )
        )
