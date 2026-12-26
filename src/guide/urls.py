from django.urls import path

from guide import views

urlpatterns = [
    path("", views.guide_list, name="guide-list"),
    path("new/", views.guide_form, name="guide-create"),
    path("<int:pk>/", views.guide_detail, name="guide-detail"),
    path("<int:pk>/edit/", views.guide_form, name="guide-edit"),
]
