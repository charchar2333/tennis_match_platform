"""路由汇总。主责：周启泰。"""
from django.urls import include, path

from config.views import home

urlpatterns = [
    path("", home, name="home"),
    path("accounts/", include("accounts.urls")),
    path("org/", include("org.urls")),
    path("audit/", include("audit.urls")),
    path("leave/", include("leave.urls")),
    path("notices/", include("notice.urls")),
    path("guide/", include("guide.urls")),
    path("assistant/", include("assistant.urls")),
    path("matches/", include("matches.urls")),
]
