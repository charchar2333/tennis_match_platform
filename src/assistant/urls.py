from django.urls import path

from assistant import views

urlpatterns = [
    path("", views.assistant_workspace, name="assistant-workspace"),
    path("tournaments/<int:pk>/schedule/", views.schedule_workflow, name="assistant-schedule-workflow"),
    path("fixtures/<int:fixture_pk>/reassign/", views.reassignment_workflow, name="assistant-reassignment-workflow"),
    path("drafts/<int:pk>/apply/", views.draft_apply, name="assistant-draft-apply"),
    path("drafts/<int:pk>/discard/", views.draft_discard, name="assistant-draft-discard"),
]
