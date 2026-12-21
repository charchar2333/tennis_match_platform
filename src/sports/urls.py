from django.urls import path

from sports import views

urlpatterns = [
    path("", views.sport_list, name="sports-list"),
    path("new/", views.sport_create, name="sports-create"),
    path("<slug:slug>/", views.sport_detail, name="sports-detail"),
    path("<slug:slug>/edit/", views.sport_edit, name="sports-edit"),
]
