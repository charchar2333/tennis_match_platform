from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from audit.forms import AuditLogFilter
from audit.models import ACTION_LABELS, AuditLog
from org.permissions import require_manager


@never_cache
@login_required
@require_safe
def audit_log_list(request):
    require_manager(request.user)

    records = AuditLog.objects.all()
    actions = records.exclude(action="").order_by("action").values_list("action", flat=True).distinct()
    form = AuditLogFilter(request.GET)
    form.fields["action"].choices = [("", "全部操作")] + [
        (action, ACTION_LABELS.get(action, action)) for action in actions
    ]

    status = 200
    if form.is_valid():
        filters = {
            "at__date__gte": form.cleaned_data["start"],
            "at__date__lte": form.cleaned_data["end"],
            "actor__username__iexact": form.cleaned_data["actor"],
            "action": form.cleaned_data["action"],
        }
        records = records.filter(**{field: value for field, value in filters.items() if value})
    else:
        records = records.none()
        status = 400

    ordered_records = records.select_related("actor").order_by("-at", "-pk")
    page = Paginator(ordered_records, 50).get_page(request.GET.get("page"))
    return render(request, "audit/log_list.html", {"form": form, "page_obj": page}, status=status)
