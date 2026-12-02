from django.urls import path

from .views import HomeView, demo

app_name = "core"
urlpatterns = [
    path("", HomeView.as_view(), name="home"),
    path("demo/", demo, name="demo"),
]
