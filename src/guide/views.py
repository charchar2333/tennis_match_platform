"""网球社指南查阅与维护视图。主责：周启泰。对应 UC-17、SEC-REQ-03。"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from audit.services import client_ip
from guide.forms import GuideEntryForm
from guide.models import GuideCategory, GuideEntry
from guide.services import GuideError, save_guide_entry, visible_guides
from matches.catalog import visible_events
from matches.models import STAFF_ROLES
from org.permissions import require_role


@never_cache
@login_required
@require_safe
def guide_list(request):
    can_manage = request.user.role in STAFF_ROLES
    category = request.GET.get("category", "")
    if category not in set(GuideCategory.values):
        category = ""
    entries = visible_guides(request.user, category or None)
    return_event = None
    event_param = request.GET.get("tournament", "").strip()
    if event_param.isdigit():
        return_event = visible_events(request.user).filter(pk=int(event_param)).first()
    return render(
        request,
        "guide/list.html",
        {
            "entries": entries,
            "categories": GuideCategory.choices,
            "selected_category": category,
            "can_manage": can_manage,
            "return_event": return_event,
        },
    )


@never_cache
@login_required
@require_safe
def guide_detail(request, pk):
    entry = get_object_or_404(visible_guides(request.user), pk=pk)
    return render(
        request,
        "guide/detail.html",
        {
            "entry": entry,
            "can_manage": request.user.role in STAFF_ROLES,
        },
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def guide_form(request, pk=None):
    require_role(request.user, *STAFF_ROLES)
    entry = None
    initial = {}
    if pk is not None:
        entry = get_object_or_404(GuideEntry, pk=pk)
        initial = {
            "category": entry.category,
            "title": entry.title,
            "content": entry.content,
            "source_note": entry.source_note,
            "verified_date": entry.verified_date,
            "is_verified": entry.is_verified,
            "open_hours": entry.open_hours,
            "contact_info": entry.contact_info,
            "contact_verified": entry.contact_verified,
        }
    else:
        pre_cat = request.GET.get("category", "")
        if pre_cat in set(GuideCategory.values):
            initial["category"] = pre_cat

    form = GuideEntryForm(request.POST if request.method == "POST" else None, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            saved = save_guide_entry(
                request.user,
                entry=entry,
                payload=request.POST,
                ip=client_ip(request),
                **form.cleaned_data,
            )
        except GuideError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "网球社指南资料已保存。")
            return redirect("guide-detail", pk=saved.pk)
    return render(
        request,
        "guide/form.html",
        {
            "form": form,
            "entry": entry,
            "title": "编辑网球社指南" if entry else "新增网球社指南",
        },
        status=400 if form.is_bound else 200,
    )
