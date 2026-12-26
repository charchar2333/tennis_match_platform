from django.urls import path

from org import views

urlpatterns = [
    path("", views.workspace, name="org-workspace"),
    path("groups/new/", views.group_form, name="org-group-create"),
    path("groups/<int:pk>/edit/", views.group_form, name="org-group-edit"),
    path("groups/<int:pk>/delete/", views.group_delete, name="org-group-delete"),
    path("users/new/", views.member_create, name="org-member-create"),
    path("users/<int:pk>/edit/", views.member_edit, name="org-member-edit"),
    path("users/<int:pk>/delete/", views.member_delete, name="org-member-delete"),
    path("users/<int:pk>/assign/", views.member_role, name="org-member-role"),
    path("users/<int:pk>/role/", views.assign_role_view, name="assign-role"),
]
