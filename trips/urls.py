from django.urls import path

from . import views

app_name = "trips"
urlpatterns = [
    path("", views.TripListView.as_view(), name="list"),
    path("new/", views.TripCreateView.as_view(), name="create"),
    path("new/describe/", views.TripDescriptionView.as_view(), name="describe"),
    path("<int:pk>/", views.trip_detail, name="detail"),
    path("<int:pk>/generate/", views.generate_trip, name="generate"),
    path("<int:pk>/generate/status/", views.pipeline_status, name="pipeline_status"),
    path("<int:pk>/edit/", views.TripUpdateView.as_view(), name="edit"),
    path("<int:pk>/delete/", views.TripDeleteView.as_view(), name="delete"),
    path("<int:pk>/preference/", views.PreferenceView.as_view(), name="preference"),
    path("<int:pk>/invite/", views.invite, name="invite"),
    path("<int:pk>/invite/<uuid:invitation_id>/revoke/", views.revoke_invite, name="revoke_invite"),
    path("<int:pk>/members/<int:membership_id>/revoke/", views.revoke_member, name="revoke_member"),
    path("join/<str:token>/", views.InvitationView.as_view(), name="join"),
]
