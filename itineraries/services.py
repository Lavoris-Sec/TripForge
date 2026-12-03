"""Read route inputs and validate itinerary edits under the trip lock."""

from decimal import Decimal

from trips.models import Transport

from .scheduling import minute

JOURNEY_PROFILES = {Transport.CAR: "driving-car", Transport.BICYCLE: "cycling-regular"}


def point(latitude, longitude):
    return [float(longitude), float(latitude)] if latitude is not None and longitude is not None else None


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
        {"name": stop.place.name, "point": point(stop.place.latitude, stop.place.longitude)}
        for stop in day.stops.select_related("place").all()
    ]


def route_signature(profile, markers):
    return {"profile": profile, "points": [marker["point"] for marker in markers]}


def current_route(route, signature):
    return route if route.get("input") == signature else {}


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
