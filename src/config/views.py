"""演示首页。主责：周启泰。"""
from django.shortcuts import render


def home(request):
    return render(request, "home.html")
