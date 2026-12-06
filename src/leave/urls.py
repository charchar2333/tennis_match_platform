from django.urls import path

from leave.views import decide_view, detail, submit_view

urlpatterns = [
    path("submit/", submit_view, name="leave-submit"),
    path("<int:pk>/", detail, name="leave-detail"),
    path("<int:pk>/decide/", decide_view, name="leave-decide"),
]
