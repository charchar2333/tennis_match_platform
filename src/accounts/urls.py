from django.urls import path

from accounts.views import login_view, logout_view, password_change_view, register_view

urlpatterns = [
    path("login/", login_view, name="login"),
    path("register/", register_view, name="register"),
    path("logout/", logout_view, name="logout"),
    path("password/", password_change_view, name="password-change"),
]
