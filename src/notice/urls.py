from django.urls import path

from notice import views

urlpatterns = [
    path("", views.notice_list, name="notice-list"),
    path("new/", views.notice_create, name="notice-create"),
    path("<int:pk>/", views.notice_detail, name="notice-detail"),
    path("<int:pk>/edit/", views.notice_edit, name="notice-edit"),
    path("<int:pk>/withdraw/", views.notice_withdraw, name="notice-withdraw"),
    path("<int:pk>/publish/", views.notice_publish, name="notice-publish"),
]
