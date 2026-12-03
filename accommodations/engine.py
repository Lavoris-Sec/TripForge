"""Bounded accommodation search. This module has no Django or network dependencies."""

import re
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from math import asin, cos, radians, sin, sqrt
from time import monotonic

from providers.contracts import WEB_SOURCES, Availability, Listing, PriceUnit, SearchCriteria
from providers.search import mark_duplicates


@dataclass(frozen=True, slots=True)
class Plan:
    listings: tuple[Listing, ...]
    assigned: tuple[int, ...]
    costs: tuple[Decimal, ...]
    total: Decimal
    diameter_m: float
    verified_availability: bool
    estimated_price: bool
    preference_hits: int


@dataclass(frozen=True, slots=True)
class Selection:
    plans: tuple[Plan, ...] = ()
    recommendations: tuple[tuple[str, Plan], ...] = ()
    limited: bool = False
    timed_out: bool = False


def haversine_m(first: tuple[float, float], second: tuple[float, float]) -> float:
    lat1, lon1 = map(radians, first)
    lat2, lon2 = map(radians, second)
    term = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * 6_371_008.8 * asin(sqrt(min(1.0, term)))


def distinct_web_units(first: Listing, second: Listing) -> bool:
    """Keep ambiguous web ads at the same pin as separate choices, never as a pair."""
    if first.source not in WEB_SOURCES or second.source not in WEB_SOURCES:
        return True
    if first.latitude is None or (first.latitude, first.longitude) != (second.latitude, second.longitude):
        return True
    units = [re.search(r"\bкв(?:артира)?\.?\s*(\d+[а-яa-z]?)\b", item.address or "", re.I)
             for item in (first, second)]
    return bool(units[0] and units[1] and units[0][1].casefold() != units[1][1].casefold())


def _availability(listing: Listing, criteria: SearchCriteria) -> Availability:
    start, end = listing.availability_from, listing.availability_to
    if start is None or end is None or start >= end or listing.availability_checked_at is None:
        return Availability.UNKNOWN
    if listing.availability == Availability.UNAVAILABLE and start < criteria.check_out and end > criteria.check_in:
        return Availability.UNAVAILABLE
    if listing.availability == Availability.AVAILABLE and start <= criteria.check_in and end >= criteria.check_out:
        return Availability.AVAILABLE
    return Availability.UNKNOWN


def stay_cost(listing, nights, guests=1):
    period = nights if listing.price_unit == PriceUnit.NIGHT else 1
    extra = max(0, guests - listing.included_guests) if listing.included_guests else 0
    return period * (listing.price + extra * (listing.extra_guest_price or Decimal(0))) + (listing.fees or Decimal(0))


def allocate(records, guests, nights, *, balanced=False):
    """Assign one guest per unit, then choose the next seat by price or occupancy."""
    assigned = [1] * len(records)
    for _ in range(guests - len(records)):
        def rank(index):
            listing, count = records[index], assigned[index]
            marginal = stay_cost(listing, nights, count + 1) - stay_cost(listing, nights, count)
            return (count, marginal) if balanced else (marginal, count)

        free = (index for index, listing in enumerate(records) if assigned[index] < listing.capacity)
        assigned[min(free, key=rank)] += 1
    return tuple(assigned), tuple(stay_cost(item, nights, count) for item, count in zip(records, assigned, strict=True))


def select_plans(
    listings: list[Listing], criteria: SearchCriteria, *, budget: Decimal,
    radius_m: int, housing_types: tuple[str, ...] = (), preferences: tuple[str, ...] = (),
    max_objects: int = 3, max_candidates: int = 40, time_limit: float = 1.0,
) -> Selection:
    """Keep up to 30 low-cost plans plus the separately ranked recommendations."""
    if not 1 <= max_objects <= 6 or not 1 <= max_candidates <= 200 or time_limit <= 0:
        raise ValueError("Некорректные лимиты подбора жилья.")
    deadline = monotonic() + time_limit
    nights = (criteria.check_out - criteria.check_in).days
    candidates = []
    for listing, duplicate in mark_duplicates(listings):
        if monotonic() >= deadline:
            return Selection(limited=True, timed_out=True)
        if (
            duplicate or listing.city.casefold() != criteria.city.casefold()
            or listing.currency != "BYN" or not listing.capacity
            or listing.price_unit not in (PriceUnit.NIGHT, PriceUnit.STAY)
            or (housing_types and listing.type not in housing_types)
        ):
            continue
        availability = _availability(listing, criteria)
        cost = stay_cost(listing, nights)
        if availability != Availability.UNAVAILABLE and cost <= budget:
            candidates.append((cost, listing, availability))
    candidates.sort(key=lambda item: (item[0], item[1].source, item[1].source_url))
    limited = len(candidates) > max_candidates
    candidates = candidates[:max_candidates]

    @lru_cache(maxsize=None)
    def distance(first, second):
        a, b = candidates[first][1], candidates[second][1]
        if None in (a.latitude, a.longitude, b.latitude, b.longitude) or not distinct_web_units(a, b):
            return float("inf")
        return haversine_m((float(a.latitude), float(a.longitude)), (float(b.latitude), float(b.longitude)))

    @lru_cache(maxsize=None)
    def remaining_capacity(start, slots):
        capacities = sorted((item[1].capacity for item in candidates[start:]), reverse=True)
        return sum(capacities[:slots])

    plans = []

    def visit(indices, start, capacity, total, diameter):
        if monotonic() >= deadline:
            raise TimeoutError
        if capacity >= criteria.guests:
            selected = [candidates[i] for i in indices]
            records = tuple(item[1] for item in selected)
            # Every unit must contribute an essential seat; supersets add no required capacity.
            if capacity - min(listing.capacity for listing in records) >= criteria.guests:
                return
            for assigned, costs in dict.fromkeys(allocate(records, criteria.guests, nights, balanced=balanced)
                                                 for balanced in (False, True)):
                final = sum(costs)
                if final <= budget:
                    plans.append(Plan(
                        records, assigned, costs, final, diameter,
                        all(item[2] == Availability.AVAILABLE for item in selected),
                        any(listing.price_from or listing.fees is None for listing in records),
                        sum(preferences.count(listing.type) for listing in records),
                    ))
            return

        slots = max_objects - len(indices)
        if slots == 0 or capacity + remaining_capacity(start, slots) < criteria.guests:
            return
        for i in range(start, len(candidates)):
            cost, listing, _ = candidates[i]
            new_total = total + cost
            if new_total > budget:
                break
            new_diameter = max((distance(j, i) for j in indices), default=0.0)
            if new_diameter <= radius_m:
                visit(
                    (*indices, i), i + 1, capacity + listing.capacity, new_total,
                    max(diameter, new_diameter),
                )

    try:
        visit((), 0, 0, Decimal(0), 0.0)
    except TimeoutError:
        # Returning an incomplete prefix would make recommendations depend on machine speed.
        return Selection(limited=True, timed_out=True)
    if not plans:
        return Selection(limited=limited)

    def economy(plan):
        return plan.total, len(plan.listings), plan.diameter_m, -plan.preference_hits

    def balanced(plan):
        score = (
            float(plan.total / (budget or Decimal(1))) * 0.55
            + plan.diameter_m / max(radius_m, 1) * 0.25
            + len(plan.listings) / max_objects * 0.20
        )
        return score, -plan.preference_hits, economy(plan)

    def comfort(plan):
        spread = max(plan.assigned) - min(plan.assigned)
        return len(plan.listings), spread, -plan.preference_hits, plan.diameter_m, plan.total

    plans.sort(key=economy)
    recommendations = (
        ("economy", plans[0]), ("balanced", min(plans, key=balanced)),
        ("comfort", min(plans, key=comfort)),
    )
    return Selection(tuple(plans[:30]), recommendations, limited)
