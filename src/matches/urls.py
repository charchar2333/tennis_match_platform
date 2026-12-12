from django.urls import path

from matches.views import publish_view, registration_detail

urlpatterns = [
    path("registrations/<int:pk>/", registration_detail, name="registration-detail"),
    path("fixtures/<int:pk>/publish/", publish_view, name="publish-result"),
]
