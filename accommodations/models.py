from dataclasses import fields

from django.conf import settings
from django.db import models
from django.db.models import Q

from providers.contracts import Listing
from trips.models import Trip


class SourceListing(models.Model):
    """Private, normalized listing imported into a specific trip."""

    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name="source_listings")
    source = models.CharField(max_length=40)
    external_id = models.CharField(max_length=200, null=True, blank=True)
    source_url = models.URLField(max_length=2048)
    title = models.CharField(max_length=200)
    type = models.CharField(max_length=12)
    city = models.CharField(max_length=100)
    city_key = models.CharField(max_length=200)
    address = models.CharField(max_length=200, null=True, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    capacity = models.PositiveSmallIntegerField(null=True, blank=True)
    room_count = models.PositiveSmallIntegerField(null=True, blank=True)
    price = models.DecimalField(max_digits=9, decimal_places=2)
    currency = models.CharField(max_length=3)
    price_unit = models.CharField(max_length=8)
    fees = models.DecimalField(max_digits=9, decimal_places=2, null=True, blank=True)
    price_from = models.BooleanField()
    fetched_at = models.DateTimeField()
    provenance = models.CharField(max_length=8)
    availability = models.CharField(max_length=12)
    availability_from = models.DateField(null=True, blank=True)
    availability_to = models.DateField(null=True, blank=True)
    availability_checked_at = models.DateTimeField(null=True, blank=True)
    max_guests = models.PositiveSmallIntegerField(null=True, blank=True)
    sleeping_places = models.PositiveSmallIntegerField(null=True, blank=True)
    included_guests = models.PositiveSmallIntegerField(null=True, blank=True)
    extra_guest_price = models.DecimalField(max_digits=9, decimal_places=2, null=True, blank=True)
    quote_scope = models.CharField(max_length=64, blank=True, default="")
    coordinate_source = models.CharField(max_length=50, blank=True, default="")
    coordinate_precision = models.CharField(max_length=16, blank=True, default="")
    photo_url = models.URLField(max_length=2048, blank=True, default="")

    class Meta:
        indexes = [models.Index(fields=["trip", "city_key", "provenance"], name="listing_trip_city_provenance")]
        constraints = [
            models.UniqueConstraint(fields=["trip", "source_url"], name="listing_trip_url"),
            models.UniqueConstraint(
                fields=["trip", "source", "external_id"],
                condition=Q(external_id__isnull=False), name="listing_trip_external_id",
            ),
        ]

    def as_record(self):
        return Listing(**{field.name: getattr(self, field.name) for field in fields(Listing)})


class SearchRun(models.Model):
    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name="housing_searches")
    created_at = models.DateTimeField(auto_now_add=True)
    criteria = models.JSONField()
    demo = models.BooleanField(default=False)
    limited = models.BooleanField(default=False)
    timed_out = models.BooleanField(default=False)
    plans = models.JSONField(default=list)
    source_diagnostics = models.JSONField(default=list, blank=True)
    source_references = models.JSONField(default=list, blank=True)
    walking_distances = models.JSONField(default=dict, blank=True)


class HousingIndexEntry(models.Model):
    """Private, dated facts whose source permits reuse across the owner's trips."""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    identity = models.CharField(max_length=64)
    facts = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "identity"], name="housing_index_owner_identity")]


class AccommodationPlan(models.Model):
    trip = models.OneToOneField(Trip, on_delete=models.CASCADE, related_name="housing_plan")
    run = models.ForeignKey(SearchRun, on_delete=models.CASCADE)
    selected_index = models.PositiveSmallIntegerField()
    total = models.DecimalField(max_digits=10, decimal_places=2)
    diameter_m = models.PositiveIntegerField()
    walking_max_m = models.PositiveIntegerField(null=True, blank=True)
    demo = models.BooleanField(default=False)
    estimated_price = models.BooleanField()
    verified_availability = models.BooleanField()
    saved_at = models.DateTimeField(auto_now=True)


class PlanItem(models.Model):
    plan = models.ForeignKey(AccommodationPlan, on_delete=models.CASCADE, related_name="items")
    guests = models.PositiveSmallIntegerField()
    cost = models.DecimalField(max_digits=10, decimal_places=2)
    snapshot = models.JSONField()

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(guests__gte=1), name="plan_item_positive_guests")]
