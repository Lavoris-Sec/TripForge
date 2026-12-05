from django.db import models
from django.db.models import F, Q

from providers.names import short_name
from trips.models import Trip


class Journey(models.Model):
    trip = models.OneToOneField(Trip, on_delete=models.CASCADE, related_name="journey")
    origin_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    origin_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    destination_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    destination_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    departure = models.DateTimeField(null=True, blank=True)
    arrival = models.DateTimeField(null=True, blank=True)
    ticket_url = models.URLField(max_length=2048, blank=True)
    notes = models.CharField(max_length=500, blank=True)
    route = models.JSONField(default=dict, blank=True)
    point_sources = models.JSONField(default=dict, blank=True)


class Place(models.Model):
    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name="places")
    name = models.CharField(max_length=120)
    category = models.CharField(max_length=60, blank=True)
    address = models.CharField(max_length=200, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    open_from = models.TimeField(null=True, blank=True)
    open_until = models.TimeField(null=True, blank=True)
    visit_minutes = models.PositiveSmallIntegerField(default=60)
    cost = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    source = models.CharField(max_length=12, default="manual")
    external_id = models.CharField(max_length=80, null=True, blank=True)
    source_url = models.URLField(max_length=2048, blank=True)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["trip", "source", "external_id"], name="place_trip_source_id"),
        ]

    def __str__(self):
        return self.name

    @property
    def display_name(self):
        return self.name if self.source == "manual" else short_name(self.name, 100)


class Deal(models.Model):
    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name="deals")
    title = models.CharField(max_length=120)
    source_url = models.URLField(max_length=2048)
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    valid_until = models.DateField(null=True, blank=True)
    valid_from = models.DateField(null=True, blank=True)
    source = models.CharField(max_length=12, default="manual")
    terms = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["title", "pk"]
        constraints = [models.UniqueConstraint(fields=["trip", "source_url"], name="deal_trip_url")]


class ItineraryDay(models.Model):
    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name="itinerary_days")
    date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    budget = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    route = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["date", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["trip", "date"], name="itinerary_trip_date"),
            models.CheckConstraint(condition=Q(end_time__gt=F("start_time")), name="itinerary_valid_day_window"),
        ]


class ItineraryStop(models.Model):
    day = models.ForeignKey(ItineraryDay, on_delete=models.CASCADE, related_name="stops")
    place = models.ForeignKey(Place, on_delete=models.CASCADE, related_name="stops")
    start_time = models.TimeField()
    minutes = models.PositiveSmallIntegerField()

    class Meta:
        ordering = ["start_time", "pk"]
        constraints = [models.UniqueConstraint(fields=["day", "place"], name="itinerary_unique_place")]
