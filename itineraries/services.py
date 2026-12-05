"""Read route inputs and validate itinerary edits under the trip lock."""

from decimal import Decimal
from math import isfinite

from django.db.models import Q
from django.utils import timezone

from trips.models import Transport

from .planning import logistics
from .scheduling import minute, transfer_minutes

JOURNEY_PROFILES = {Transport.CAR: "driving-car", Transport.BICYCLE: "cycling-regular"}


def point(latitude, longitude):
    try:
        lon, lat = float(longitude), float(latitude)
    except (TypeError, ValueError, OverflowError):
        return None
    if isfinite(lon) and isfinite(lat) and -180 <= lon <= 180 and -90 <= lat <= 90:
        return [lon, lat]
    return None


def journey_markers(trip, journey):
    if journey is None:
        return []
    return [
        {"name": " · ".join(filter(None, trip.endpoint(role))), "point": coordinates,
         **journey.point_sources.get(role, {})}
        for role, coordinates in (
            ("origin", point(journey.origin_latitude, journey.origin_longitude)),
            ("destination", point(journey.destination_latitude, journey.destination_longitude)),
        ) if coordinates is not None
    ]


def day_points(day):
    return [
        {"name": stop.place.display_name, "point": point(stop.place.latitude, stop.place.longitude)}
        for stop in day.stops.select_related("place").all()
    ]


def route_signature(profile, markers):
    return {"profile": profile, "points": [marker["point"] for marker in markers]}


def current_route(route, signature):
    return route if route.get("input") == signature else {}


def journey_route(trip, journey):
    profile = JOURNEY_PROFILES.get(trip.transport)
    return current_route(journey.route, route_signature(profile, journey_markers(trip, journey))) if journey else {}


def day_logistics(trip, day):
    from accommodations.models import AccommodationPlan
    from accommodations.services import criteria_snapshot
    from .models import Journey

    if not trip.start_date <= day.date <= trip.end_date:
        return []
    journey = Journey.objects.filter(trip=trip).first()
    plan = AccommodationPlan.objects.filter(trip=trip).select_related("run").first()
    return logistics(trip, day, journey_route(trip, journey), journey,
                     housing=bool(plan and plan.run.criteria == criteria_snapshot(trip)))


def timeline(stops, events):
    ordered = sorted(stops, key=lambda stop: stop.start_time)

    def appointment(stop, previous):
        start = minute(stop.start_time)
        overlaps = any(start < end and start + stop.minutes > begin for begin, end in
                       (event["blocked"] for event in events))
        travel_short = previous is not None and (
            start < minute(previous.start_time) + previous.minutes + transfer_minutes(previous.place, stop.place)
        )
        return {"start": stop.start_time, "stop": stop, "overlaps": overlaps or travel_short}

    return sorted([*events, *(appointment(stop, ordered[i - 1] if i else None) for i, stop in enumerate(ordered))],
                  key=lambda item: item["start"])


def trip_deals(trip):
    return trip.deals.filter(valid_until__gte=max(timezone.localdate(), trip.end_date)).filter(
        Q(valid_from__isnull=True) | Q(valid_from__lte=trip.start_date),
    )


def validate_stop(day, place, start_time, duration, existing):
    start, end = minute(start_time), minute(start_time) + duration
    if start < minute(day.start_time) or end > minute(day.end_time):
        return "Посещение должно полностью помещаться в окно дня."
    if place.open_from is not None and start < minute(place.open_from):
        return "Посещение начинается до открытия."
    if place.open_until is not None and end > minute(place.open_until):
        return "Посещение заканчивается после закрытия."
    for stop in existing:
        if stop.place_id == place.pk:
            return "Это место уже есть в плане дня."
        other = minute(stop.start_time)
        if start < other + stop.minutes and end > other:
            return "Время пересекается с другим посещением."
    total = sum((stop.place.cost or Decimal(0) for stop in existing), Decimal(0)) + (place.cost or Decimal(0))
    if day.budget is not None and total > day.budget:
        return "Известная стоимость посещений превышает бюджет дня."
    return None
