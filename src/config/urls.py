"""路由汇总。主责：周启泰。"""
from django.urls import include, path

from config.views import home

urlpatterns = [
    path("", home, name="home"),
    path("accounts/", include("accounts.urls")),
    path("org/", include("org.urls")),
    path("audit/", include("audit.urls")),
    path("leave/", include("leave.urls")),
    path("matches/", include("matches.urls")),
    path("notice/", include("notice.urls")),
    path("sports/", include("sports.urls")),
    path("assistant/", include("assistant.urls")),
]
