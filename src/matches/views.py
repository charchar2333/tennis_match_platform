"""报名读取与赛果发布入口。主责：周启泰。"""
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST

from audit.services import client_ip
from matches.models import Fixture, Registration
from matches.services import DirectResultError, MatchError, publish_result
from org.models import User


@login_required
def registration_detail(request, pk):
    registration = Registration.objects.visible_to(request.user).filter(pk=pk).first()
    if registration is None:
        raise Http404
    return JsonResponse(
        {"id": registration.id, "tournament_id": registration.tournament_id}
    )


@login_required
@require_POST
def publish_view(request, pk):
    fixture = get_object_or_404(Fixture, pk=pk)
    winner = User.objects.filter(pk=request.POST.get("winner_id")).first()
    try:
        publish_result(request.user, fixture, winner, request.POST, client_ip(request))
    except DirectResultError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except PermissionDenied as exc:
        return JsonResponse({"error": str(exc)}, status=403)
    except MatchError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"id": fixture.id, "result_published": fixture.result_published})
