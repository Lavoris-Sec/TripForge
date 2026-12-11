from django.urls import path

from . import views
from .reserve_views import ManualReserveView, operator_queue, refresh_hours

app_name = "trips"
urlpatterns = [
    path("", views.TripListView.as_view(), name="list"),
    path("new/", views.TripCreateView.as_view(), name="create"),
    path("new/describe/", views.TripDescriptionView.as_view(), name="describe"),
    path("new/describe/<uuid:request_id>/", views.describe_wait, name="describe_wait"),
    path("address-suggestions/", views.address_suggestions, name="address_suggestions"),
    path("operator/", operator_queue, name="operator_queue"),
    path("<int:pk>/", views.trip_detail, name="detail"),
    path("<int:pk>/generate/", views.generate_trip, name="generate"),
    path("<int:pk>/generate/status/", views.pipeline_status, name="pipeline_status"),
    path("<int:pk>/reserve/", ManualReserveView.as_view(), name="manual_reserve"),
    path("<int:pk>/places/hours/", refresh_hours, name="refresh_hours"),
    path("<int:pk>/edit/", views.TripUpdateView.as_view(), name="edit"),
    path("<int:pk>/delete/", views.TripDeleteView.as_view(), name="delete"),
    path("<int:pk>/preference/", views.PreferenceView.as_view(), name="preference"),
    path("<int:pk>/invite/", views.invite, name="invite"),
    path("<int:pk>/invite/<uuid:invitation_id>/revoke/", views.revoke_invite, name="revoke_invite"),
    path("<int:pk>/members/<int:membership_id>/revoke/", views.revoke_member, name="revoke_member"),
    path("join/<str:token>/", views.InvitationView.as_view(), name="join"),
]
