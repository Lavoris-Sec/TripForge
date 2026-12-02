from django.urls import path

from . import views

app_name = "accommodations"
urlpatterns = [
    path("", views.housing, name="housing"),
    path("import/", views.ListingImportView.as_view(), name="import"),
    path("search/", views.search, name="search"),
    path("walking/", views.calculate_walking, name="walking"),
    path("listings/<int:listing_id>/coordinates/", views.CoordinatesView.as_view(), name="coordinates"),
    path("runs/<int:run_id>/", views.results, name="results"),
    path("runs/<int:run_id>/plans/<int:index>/save/", views.save, name="save"),
]
