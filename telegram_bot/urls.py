from django.urls import path

from . import views

app_name = "telegram_bot"
urlpatterns = [
    path("", views.profile, name="profile"),
    path("code/", views.create_code, name="code"),
    path("unlink/code/", views.unlink_code, name="unlink_code"),
    path("unlink/", views.unlink, name="unlink"),
]
