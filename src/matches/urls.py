from django.urls import path

from matches import views

urlpatterns = [
    path("", views.tournament_list, name="tournament-list"),
    path("new/", views.tournament_create, name="tournament-create"),
    path("<int:pk>/", views.tournament_detail, name="tournament-detail"),
    path("<int:pk>/edit/", views.tournament_edit, name="tournament-edit"),
    path("<int:pk>/publish/", views.tournament_publish, name="tournament-publish"),
    path("<int:pk>/register/", views.register, name="tournament-register"),
    path("<int:pk>/registrations/", views.tournament_registrations, name="tournament-registrations"),
    path("<int:pk>/fixtures/new/", views.fixture_form, name="fixture-create"),
    path("<int:pk>/fixtures/<int:fixture_pk>/edit/", views.fixture_form, name="fixture-edit"),
    path("registrations/mine/", views.my_registrations, name="my-registrations"),
    path("registrations/<int:pk>/", views.registration_detail, name="registration-detail"),
    path("fixtures/mine/", views.my_fixtures, name="my-fixtures"),
    path("fixtures/<int:pk>/schedule/", views.schedule_publish, name="schedule-publish"),
    path("fixtures/<int:pk>/claim/", views.fixture_claim, name="fixture-claim"),
    path("fixtures/<int:pk>/result/", views.result_record, name="result-record"),
    path("fixtures/<int:pk>/publish/", views.publish_view, name="publish-result"),
]
