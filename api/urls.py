from django.urls import path

from . import views

app_name = "api"
urlpatterns = [
    path("trips/", views.TripsView.as_view(), name="trips"),
    path("trips/<int:trip_id>/", views.TripDetailView.as_view(), name="trip"),
    path("trips/<int:trip_id>/members/", views.MembersView.as_view(), name="members"),
    path("trips/<int:trip_id>/housing/", views.HousingPlanView.as_view(), name="housing"),
    path("trips/<int:trip_id>/itinerary/", views.ItineraryView.as_view(), name="itinerary"),
    path("trips/<int:trip_id>/expenses/", views.ExpensesView.as_view(), name="expenses"),
    path("trips/<int:trip_id>/polls/", views.PollsView.as_view(), name="polls"),
    path("trips/<int:trip_id>/polls/<int:poll_id>/vote/", views.VoteView.as_view(), name="vote"),
]
