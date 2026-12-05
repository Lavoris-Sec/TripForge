"""Fit places into a local-time day window using a deterministic greedy pass."""

import re
from datetime import time
from decimal import Decimal


def minute(value):
    return value.hour * 60 + value.minute


def _words(text):
    return set(re.findall(r"[^\W\d_]+", text.casefold()))


def propose_stops(day, places, existing, interests, *, allow_unknown_cost=False, reserved=()):
    used = {stop.place_id for stop in existing}
    expense = sum((stop.place.cost or Decimal(0) for stop in existing), Decimal(0))
    if day.budget is not None and not allow_unknown_cost and any(stop.place.cost is None for stop in existing):
        return []
    current = minute(day.start_time)
    occupied = sorted([*reserved, *((minute(stop.start_time) - 15, minute(stop.start_time) + stop.minutes + 15)
                                    for stop in existing)])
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
        start = max(current, minute(place.open_from) if place.open_from is not None else 0)
        for begins, ends in occupied:
            if start < ends and start + place.visit_minutes > begins:
                start = ends
        close = min(minute(day.end_time), minute(place.open_until) if place.open_until is not None else 1440)
        if start + place.visit_minutes > close:
            continue
        proposed.append((place, time(start // 60, start % 60), place.visit_minutes))
        expense += place.cost or Decimal(0)
        current = start + place.visit_minutes + 15
    return proposed
