"""报名时段与赛果发布。主责：周启泰。对应 SEC-REQ-08、SEC-REQ-11。"""
from django.db import IntegrityError
from django.utils import timezone

from audit.services import record
from matches.models import Registration
from org.models import Role
from org.permissions import require_role


class RegistrationError(Exception):
    pass


class DirectResultError(Exception):
    def __init__(self):
        super().__init__("请求不得携带目标状态")


class MatchError(Exception):
    pass


def register_player(player, tournament):
    now = timezone.now()
    if player.role != Role.PLAYER:
        raise RegistrationError("只有选手可以报名")
    if not tournament.published:
        raise RegistrationError("赛事未发布")
    if now < tournament.signup_start or now > tournament.signup_end:
        raise RegistrationError("不在报名时段")
    if Registration.objects.filter(tournament=tournament, player=player).exists():
        raise RegistrationError("不能重复报名")
    try:
        return Registration.objects.create(tournament=tournament, player=player)
    except IntegrityError as exc:
        raise RegistrationError("不能重复报名") from exc


def publish_result(staff, fixture, winner, payload, ip):
    if "status" in payload or "result_published" in payload:
        raise DirectResultError()
    require_role(staff, Role.MANAGER, Role.STAFF)
    if winner is None or winner.id not in {fixture.player_a_id, fixture.player_b_id}:
        raise MatchError("胜者不是该场选手")
    if fixture.result_published:
        raise MatchError("赛果已发布")
    fixture.winner = winner
    fixture.result_published = True
    fixture.save(update_fields=["winner", "result_published"])
    record(
        actor=staff,
        action="result_publish",
        ip=ip,
        before="unpublished",
        after="published",
    )
    return fixture
