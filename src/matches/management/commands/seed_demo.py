from pathlib import Path

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from org.models import Role, User, WorkGroup


class Command(BaseCommand):
    help = "Create role accounts in a disposable local development database."

    def add_arguments(self, parser):
        parser.add_argument("--password-file", type=str, required=True)

    def handle(self, *args, **options):
        if not settings.DEBUG or settings.SETTINGS_MODULE != "config.settings":
            raise CommandError("请在独立演示数据库中使用 config.settings 和 DJANGO_DEBUG=true")
        password = Path(options["password_file"]).read_text(encoding="utf-8-sig").rstrip("\r\n")
        validate_password(password)
        accounts = {
            "demo_manager": Role.MANAGER, "demo_staff": Role.STAFF,
            "demo_player_a": Role.PLAYER, "demo_player_b": Role.PLAYER,
            "demo_player_c": Role.PLAYER, "demo_ref_a": Role.REFEREE,
            "demo_ref_b": Role.REFEREE,
        }
        with transaction.atomic():
            group, _ = WorkGroup.objects.get_or_create(name="网球演示组")
            for username, role in accounts.items():
                if User.objects.filter(username=username).exists():
                    raise CommandError(f"账号 {username} 已存在，请使用新的演示数据库")
                User.objects.create_user(username, password=password, role=role, work_group=group)
        self.stdout.write(self.style.SUCCESS("已创建演示账号 " + ", ".join(accounts)))
