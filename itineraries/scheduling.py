"""Fit places into a local-time day window using a deterministic greedy pass."""

import re
from datetime import time
from decimal import Decimal
from math import ceil

from accommodations.engine import haversine_m


def minute(value):
    return value.hour * 60 + value.minute


def _words(text):
    return set(re.findall(r"[^\W\d_]+", text.casefold()))


def transfer_minutes(first, second):
    """Reserve time for local travel using a straight-line estimate and a buffer."""
    if first is None or second is None:
        return 15
    a = (first.latitude, first.longitude)
    b = (second.latitude, second.longitude)
    if None in (*a, *b):
        return 15
    distance = haversine_m(tuple(map(float, a)), tuple(map(float, b)))
    # Allow for a longer path and a walking pace of about four km/h.
    return max(15, ceil(distance * 1.25 / (4000 / 60)))


def propose_stops(day, places, existing, interests, *, allow_unknown_cost=False, reserved=()):
    used = {stop.place_id for stop in existing}
    expense = sum((stop.place.cost or Decimal(0) for stop in existing), Decimal(0))
    if day.budget is not None and not allow_unknown_cost and any(stop.place.cost is None for stop in existing):
        return []
    current = minute(day.start_time)
    previous = None
    keywords = _words(interests)
    options = sorted(places, key=lambda place: (
        -len(keywords & _words(f"{place.category} {place.name}")), place.open_from is None,
        place.cost is None, place.cost or Decimal(0), place.name.casefold(), place.pk,
    ))
    proposed = []
    for place in options:
        if place.pk in used:
            continue
        if day.budget is not None and (
            (place.cost is None and not allow_unknown_cost) or expense + (place.cost or Decimal(0)) > day.budget
        ):
            continue
        occupied = sorted([*reserved, *((minute(stop.start_time) - transfer_minutes(place, stop.place),
                                         minute(stop.start_time) + stop.minutes + transfer_minutes(stop.place, place))
                                        for stop in existing)])
        start = max(current + (transfer_minutes(previous, place) if previous is not None else 0),
                    minute(place.open_from) if place.open_from is not None else 0)
        for begins, ends in occupied:
            if start < ends and start + place.visit_minutes > begins:
                start = ends
        close = min(minute(day.end_time), minute(place.open_until) if place.open_until is not None else 1440)
        if start + place.visit_minutes > close:
            continue
        proposed.append((place, time(start // 60, start % 60), place.visit_minutes))
        expense += place.cost or Decimal(0)
        current = start + place.visit_minutes
        previous = place
    return proposed
