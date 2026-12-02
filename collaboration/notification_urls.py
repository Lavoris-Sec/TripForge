from django.urls import path

from . import views

app_name = "collaboration_notifications"
urlpatterns = [
    path("", views.notifications, name="list"),
    path("<int:notification_id>/read/", views.read_notification, name="read"),
]
