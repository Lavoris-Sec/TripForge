from django.urls import path

from . import views

app_name = "aibridge"
urlpatterns = [
    path("health/", views.health, name="health"),
    path("requests/", views.request_list, name="list"),
    path("requests/<uuid:request_id>/", views.request_detail, name="detail"),
    path("requests/<uuid:request_id>/claim/", views.request_claim, name="claim"),
    path("requests/<uuid:request_id>/release/", views.request_release, name="release"),
    path("requests/<uuid:request_id>/cancel/", views.request_cancel, name="cancel"),
    path("requests/<uuid:request_id>/answer/", views.request_answer, name="answer"),
]
