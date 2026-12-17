from django.urls import path

from org import views

urlpatterns = [
    path("", views.org_workspace, name="org-workspace"),
    path("groups/new/", views.org_group_create, name="org-group-create"),
    path("groups/<int:pk>/edit/", views.org_group_edit, name="org-group-edit"),
    path("groups/<int:pk>/delete/", views.org_group_delete, name="org-group-delete"),
    path("users/new/", views.org_member_create, name="org-member-create"),
    path("users/<int:pk>/edit/", views.org_member_edit, name="org-member-edit"),
    path("users/<int:pk>/delete/", views.org_member_delete, name="org-member-delete"),
    path("users/<int:pk>/role/", views.assign_role_view, name="assign-role"),
]
