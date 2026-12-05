from django.urls import path

from . import views

app_name = "accommodations"
urlpatterns = [
    path("", views.housing, name="housing"),
    path("import/", views.ListingImportView.as_view(), name="import"),
    path("offer/", views.VerifiedOfferView.as_view(), name="offer"),
    path("runs/<int:run_id>/references/<int:index>/offer/", views.VerifiedOfferView.as_view(), name="reference_offer"),
    path("search/", views.search, name="search"),
    path("search/online/", views.search_online, name="search_online"),
    path("search/brave/", views.search_brave, name="search_brave"),
    path("walking/", views.calculate_walking, name="walking"),
    path("listings/<int:listing_id>/coordinates/", views.CoordinatesView.as_view(), name="coordinates"),
    path("listings/<int:listing_id>/photo/", views.ListingPhotoView.as_view(), name="photo"),
    path("runs/<int:run_id>/", views.results, name="results"),
    path("runs/<int:run_id>/plans/<int:index>/save/", views.save, name="save"),
    path("runs/<int:run_id>/plans/<int:index>/walking/", views.comparison_walking, name="comparison_walking"),
]
