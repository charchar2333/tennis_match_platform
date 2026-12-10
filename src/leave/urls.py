from django.urls import path

from leave.views import apply_view, decide_view, detail, review_view, submit_view, workspace

urlpatterns = [
    path("", workspace, name="leave-workspace"),
    path("apply/", apply_view, name="leave-apply"),
    path("submit/", submit_view, name="leave-submit"),
    path("<int:pk>/", detail, name="leave-detail"),
    path("<int:pk>/decide/", decide_view, name="leave-decide"),
    path("<int:pk>/review/", review_view, name="leave-review"),
]
