"""Persistence for normalized imports and reproducible search snapshots."""

from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from math import ceil

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from collaboration.services import notify_trip
from itineraries.models import Journey
from itineraries.services import point
from providers.contracts import WEB_SOURCES, Provenance, SearchCriteria
from trips.models import MemberStatus, Preference
from trips.services import lock_trip_for

from . import housing_index
from .engine import select_plans
from .models import AccommodationPlan, PlanItem, SearchRun, SourceListing

MAX_INPUT_ROWS = 5000


@transaction.atomic
def store_import(user, trip_id, result):
    trip = lock_trip_for(user, trip_id, organizer=True).trip
    written = 0
    for record in result.records:
        values = asdict(record)
        values["city_key"] = record.city.casefold()
        if record.source in WEB_SOURCES:
            values["quote_scope"] = housing_index.quote_scope(trip)
        listings = SourceListing.objects.filter(trip=trip)
        by_url = listings.filter(source_url=record.source_url).first()
        by_id = (
            listings.filter(source=record.source, external_id=record.external_id).first()
            if record.external_id else None
        )
        if by_url and by_id and by_url.pk != by_id.pk:
            continue
        old = by_id or by_url
        if old is not None:
            if old.provenance != record.provenance:
                # Imported evidence cannot overwrite a live or demonstration row.
                continue
            if old.photo_url and not record.photo_url:
                values["photo_url"] = old.photo_url
            if record.source in WEB_SOURCES and old.quote_scope == values["quote_scope"] and old.fetched_at > record.fetched_at:
                continue
            if old.address == record.address and old.latitude is not None and (
                record.latitude is None or old.coordinate_precision in {"building", "selected"}
            ):
                for field in ("latitude", "longitude", "coordinate_source", "coordinate_precision"):
                    values[field] = getattr(old, field)
            for name, value in values.items():
                setattr(old, name, value)
            old.save(update_fields=values)
        else:
            SourceListing.objects.create(trip=trip, **values)
        written += 1
    return written


@transaction.atomic
def save_coordinates(user, trip_id, listing_id, coordinates):
    trip = lock_trip_for(user, trip_id, organizer=True).trip
    listing = get_object_or_404(SourceListing, trip=trip, pk=listing_id)
    listing.latitude = coordinates["latitude"]
    listing.longitude = coordinates["longitude"]
    listing.coordinate_source = "manual"
    listing.coordinate_precision = "selected"
    listing.save(update_fields=["latitude", "longitude", "coordinate_source", "coordinate_precision"])


def criteria_snapshot(trip):
    return {
        "city": trip.search_city.casefold(),
        "check_in": trip.start_date.isoformat(), "check_out": trip.end_date.isoformat(),
        "guests": trip.planned_guests, "budget": str(trip.housing_budget),
        "radius_m": trip.max_distance_m, "housing_types": sorted(trip.housing_types),
    }


def online_coordinates(trip):
    from providers.cities import city_point

    center = city_point(trip.search_city)
    if center:
        return list(center)
    journey = Journey.objects.filter(trip=trip).first()
    return point(journey.destination_latitude, journey.destination_longitude) if journey and not trip.endpoint("destination")[1] else None


def _plan_data(plan):
    return {
        "total": str(plan.total), "diameter_m": ceil(plan.diameter_m),
        "estimated_price": plan.estimated_price, "verified_availability": plan.verified_availability,
        "labels": [],
        "items": [
            {
                "title": item.title, "source_url": item.source_url, "source": item.source,
                "address": item.address, "availability": item.availability,
                "capacity": item.capacity, "guests": guests, "cost": str(cost),
                "max_guests": item.max_guests, "sleeping_places": item.sleeping_places,
                "included_guests": item.included_guests,
                "extra_guest_price": str(item.extra_guest_price) if item.extra_guest_price is not None else None,
                "price": str(item.price), "price_unit": item.price_unit,
                "fees": str(item.fees) if item.fees is not None else None,
                "price_from": item.price_from, "provenance": item.provenance,
                "fetched_at": item.fetched_at.isoformat(),
                "availability_checked_at": (item.availability_checked_at.isoformat()
                                            if item.availability_checked_at else None),
                "latitude": str(item.latitude) if item.latitude is not None else None,
                "longitude": str(item.longitude) if item.longitude is not None else None,
                "coordinate_source": item.coordinate_source,
                "coordinate_precision": item.coordinate_precision,
            }
            for item, guests, cost in zip(plan.listings, plan.assigned, plan.costs, strict=True)
        ],
    }


def dated_snapshot(snapshot, now):
    """Keep the original calculation visible and flag any evidence that needs refreshing."""
    plan = {**snapshot, "quote_expired": False, "items": []}
    for saved in snapshot["items"]:
        item = saved.copy()
        if item["source"] in WEB_SOURCES:
            age = now - datetime.fromisoformat(item["fetched_at"])
            if age > housing_index.OFFER_AGE:
                plan["quote_expired"] = True
            if age > housing_index.FEES_AGE:
                plan["estimated_price"] = True
            checked = item.get("availability_checked_at")
            if not checked or now - datetime.fromisoformat(checked) > housing_index.AVAILABILITY_AGE:
                plan["verified_availability"] = False
                item["availability"] = "unknown"
        plan["items"].append(item)
    return plan


def saved_snapshot(plan, now):
    return dated_snapshot({
        "estimated_price": plan.estimated_price, "verified_availability": plan.verified_availability,
        "items": [{**item.snapshot, "cost": str(item.cost), "guests": item.guests} for item in plan.items.all()],
    }, now)


@transaction.atomic
def run_search(user, trip_id, *, demo, source_result=None, expected_criteria=None, expected_coordinates=None,
               continuation=False):
    trip = lock_trip_for(user, trip_id, organizer=True).trip
    snapshot = criteria_snapshot(trip)
    if expected_criteria is not None and (snapshot != expected_criteria or online_coordinates(trip) != expected_coordinates):
        raise ValueError("Параметры поездки изменились. Запустите поиск повторно.")
    now = timezone.now()
    if source_result is not None:
        housing_index.observe(user, source_result.records)
        store_import(user, trip_id, source_result)
    if not trip.search_city:
        return SearchRun.objects.create(trip=trip, criteria=snapshot, demo=demo)
    criteria = SearchCriteria(trip.search_city, trip.start_date, trip.end_date, trip.planned_guests)
    queryset = SourceListing.objects.filter(trip=trip, city_key=criteria.city.casefold())
    if demo:
        queryset = queryset.filter(provenance=Provenance.DEMO)
    else:
        queryset = queryset.exclude(provenance=Provenance.DEMO).filter(
            ~Q(source__in=WEB_SOURCES) | Q(quote_scope=housing_index.quote_scope(trip),
                                    fetched_at__gte=now - housing_index.OFFER_AGE),
        )
        if not continuation and source_result and any(item.source.casefold() in WEB_SOURCES
                                                     for item in source_result.diagnostics):
            urls = [item.source_url for item in source_result.records if item.source in WEB_SOURCES]
            queryset = queryset.filter(~Q(source__in=WEB_SOURCES) | Q(source_url__in=urls))
    listings = list(queryset.order_by("pk")[:MAX_INPUT_ROWS + 1])
    records = tuple(filter(None, (housing_index.refresh_offer(row.as_record(), now)
                                  for row in listings[:MAX_INPUT_ROWS])))
    records = housing_index.merge_offers(records)
    preferences = Preference.objects.filter(
        membership__trip=trip, membership__status=MemberStatus.ACTIVE,
    ).values_list("housing_types", flat=True)
    result = select_plans(
        list(housing_index.reuse_facts(user, records)), criteria,
        budget=trip.housing_budget, radius_m=trip.max_distance_m, housing_types=tuple(trip.housing_types),
        preferences=tuple(housing_type for choices in preferences for housing_type in choices),
        max_objects=settings.TRIPFORGE_MAX_LODGINGS,
    )
    snapshots = {plan: _plan_data(plan) for plan in result.plans}
    for label, plan in result.recommendations:
        if plan not in snapshots:
            snapshots[plan] = _plan_data(plan)
        snapshots[plan]["labels"].append(label)
    return SearchRun.objects.create(
        trip=trip, criteria=snapshot, demo=demo,
        plans=list(snapshots.values()), timed_out=result.timed_out,
        limited=result.limited or len(listings) > MAX_INPUT_ROWS,
        source_diagnostics=[asdict(item) for item in source_result.diagnostics] if source_result else [],
        source_references=[
            {**asdict(item), "fetched_at": item.fetched_at.isoformat()} for item in source_result.references
        ] if source_result else [],
    )


@transaction.atomic
def save_plan(user, trip_id, run_id, index, *, notify=True):
    trip = lock_trip_for(user, trip_id, organizer=True).trip
    run = get_object_or_404(SearchRun, pk=run_id, trip=trip)
    if index < 0 or index >= len(run.plans) or run.criteria != criteria_snapshot(trip):
        raise Http404
    snapshot = dated_snapshot(run.plans[index], timezone.now())
    if snapshot["quote_expired"]:
        raise Http404
    plan, _ = AccommodationPlan.objects.update_or_create(
        trip=trip,
        defaults={
            "run": run, "selected_index": index, "total": Decimal(snapshot["total"]), "demo": run.demo,
            "diameter_m": snapshot["diameter_m"], "estimated_price": snapshot["estimated_price"],
            "verified_availability": snapshot["verified_availability"],
            "walking_max_m": run.walking_distances.get(str(index)),
        },
    )
    plan.items.all().delete()
    PlanItem.objects.bulk_create(
        PlanItem(plan=plan, guests=item["guests"], cost=item["cost"], snapshot=item)
        for item in snapshot["items"]
    )
    if notify:
        notify_trip(trip, "План жилья обновлён.", actor=user)
    return plan


def walking_points(plan):
    return snapshot_walking_points([item.snapshot for item in plan.items.order_by("pk")])


def snapshot_walking_points(items):
    if len(items) < 2 or any(
        item.get("latitude") is None or item.get("longitude") is None for item in items
    ):
        return []
    return [[float(item["longitude"]), float(item["latitude"])] for item in items]


@transaction.atomic
def store_comparison_walking(user, trip_id, run_id, index, distance):
    trip = lock_trip_for(user, trip_id, organizer=True).trip
    run = get_object_or_404(SearchRun, pk=run_id, trip=trip, demo=False)
    if run.criteria != criteria_snapshot(trip) or not 0 <= index < len(run.plans):
        raise Http404
    requested = sorted(snapshot_walking_points(run.plans[index]["items"]))
    for candidate, plan in enumerate(run.plans):
        if sorted(snapshot_walking_points(plan["items"])) == requested:
            run.walking_distances[str(candidate)] = distance
    run.save(update_fields=["walking_distances"])


@transaction.atomic
def store_walking_distance(user, trip_id, plan_id, saved_at, distance):
    trip = lock_trip_for(user, trip_id, organizer=True).trip
    plan = AccommodationPlan.objects.filter(trip=trip, pk=plan_id, saved_at=saved_at).select_related("run").first()
    if plan is None or plan.run.criteria != criteria_snapshot(trip):
        return False
    plan.walking_max_m = distance
    plan.save(update_fields=["walking_max_m"])
    return True
