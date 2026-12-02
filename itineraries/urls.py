from django.urls import path

from . import views

app_name = "itineraries"
urlpatterns = [
    path("route/", views.journey, name="journey"),
    path("route/edit/", views.JourneyEditView.as_view(), name="journey_edit"),
    path("route/locate/", views.locate_journey, name="journey_locate"),
    path("route/recalculate/", views.recalculate, name="journey_recalculate"),
    path("activities/", views.activities, name="activities"),
    path("activities/new/", views.PlaceCreateView.as_view(), name="place_create"),
    path("activities/<int:place_id>/edit/", views.PlaceEditView.as_view(), name="place_edit"),
    path("activities/openstreetmap/", views.load_sights, name="load_sights"),
    path("activities/slivki/", views.DealImportView.as_view(), name="deal_import"),
    path("itinerary/", views.itinerary, name="itinerary"),
    path("itinerary/new/", views.DayCreateView.as_view(), name="day_create"),
    path("itinerary/<int:day_id>/", views.day, name="day"),
    path("itinerary/<int:day_id>/edit/", views.DayEditView.as_view(), name="day_edit"),
    path("itinerary/<int:day_id>/fill/", views.fill_day, name="fill_day"),
    path("itinerary/<int:day_id>/recalculate/", views.recalculate, name="day_recalculate"),
    path("itinerary/<int:day_id>/stops/new/", views.StopEditView.as_view(), name="stop_create"),
    path("itinerary/<int:day_id>/stops/<int:stop_id>/edit/", views.StopEditView.as_view(), name="stop_edit"),
    path("itinerary/<int:day_id>/stops/<int:stop_id>/remove/", views.remove_stop, name="stop_remove"),
]
