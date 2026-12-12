from django.urls import path

from org.views import assign_role_view

urlpatterns = [
    path("users/<int:pk>/role/", assign_role_view, name="assign-role"),
]
