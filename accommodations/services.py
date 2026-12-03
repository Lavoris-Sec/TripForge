"""Persistence for normalized imports and reproducible search snapshots."""

from dataclasses import asdict
from datetime import timedelta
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
from providers.contracts import Provenance, SearchCriteria
from trips.models import MemberStatus, Preference
from trips.services import lock_trip_for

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
    listing.save(update_fields=["latitude", "longitude"])


def criteria_snapshot(trip):
    return {
        "city": " ".join(trip.destination.split()).casefold(),
        "check_in": trip.start_date.isoformat(), "check_out": trip.end_date.isoformat(),
        "guests": trip.planned_guests, "budget": str(trip.housing_budget),
        "radius_m": trip.max_distance_m, "housing_types": sorted(trip.housing_types),
    }


def online_coordinates(trip):
    journey = Journey.objects.filter(trip=trip).first()
    return point(journey.destination_latitude, journey.destination_longitude) if journey else None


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
                "price": str(item.price), "price_unit": item.price_unit,
                "fees": str(item.fees) if item.fees is not None else None,
                "price_from": item.price_from, "provenance": item.provenance,
                "fetched_at": item.fetched_at.isoformat(),
                "latitude": str(item.latitude) if item.latitude is not None else None,
                "longitude": str(item.longitude) if item.longitude is not None else None,
            }
            for item, guests, cost in zip(plan.listings, plan.assigned, plan.costs, strict=True)
        ],
    }


@transaction.atomic
def run_search(user, trip_id, *, demo, source_result=None, expected_criteria=None, expected_coordinates=None):
    trip = lock_trip_for(user, trip_id, organizer=True).trip
    snapshot = criteria_snapshot(trip)
    if expected_criteria is not None and (snapshot != expected_criteria or online_coordinates(trip) != expected_coordinates):
        raise ValueError("Параметры поездки изменились. Запустите поиск повторно.")
    if source_result is not None:
        store_import(user, trip_id, source_result)
    criteria = SearchCriteria(trip.destination, trip.start_date, trip.end_date, trip.planned_guests)
    queryset = SourceListing.objects.filter(trip=trip, city_key=criteria.city.casefold())
    if demo:
        queryset = queryset.filter(provenance=Provenance.DEMO)
    else:
        queryset = queryset.exclude(provenance=Provenance.DEMO).filter(
            ~Q(source="tavily") | Q(fetched_at__gte=timezone.now() - timedelta(minutes=15)),
        )
        if source_result and any(item.source == "Tavily" for item in source_result.diagnostics):
            urls = [item.source_url for item in source_result.records if item.source == "tavily"]
            queryset = queryset.filter(~Q(source="tavily") | Q(source_url__in=urls))
    listings = list(queryset.order_by("pk")[:MAX_INPUT_ROWS + 1])
    preferences = Preference.objects.filter(
        membership__trip=trip, membership__status=MemberStatus.ACTIVE,
    ).values_list("housing_types", flat=True)
    result = select_plans(
        [listing.as_record() for listing in listings[:MAX_INPUT_ROWS]], criteria,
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
    snapshot = run.plans[index]
    plan, _ = AccommodationPlan.objects.update_or_create(
        trip=trip,
        defaults={
            "run": run, "selected_index": index, "total": Decimal(snapshot["total"]), "demo": run.demo,
            "diameter_m": snapshot["diameter_m"], "estimated_price": snapshot["estimated_price"],
            "verified_availability": snapshot["verified_availability"],
            "walking_max_m": None,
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
    items = list(plan.items.order_by("pk"))
    if len(items) < 2 or any(
        item.snapshot.get("latitude") is None or item.snapshot.get("longitude") is None for item in items
    ):
        return []
    return [[float(item.snapshot["longitude"]), float(item.snapshot["latitude"])] for item in items]


@transaction.atomic
def store_walking_distance(user, trip_id, plan_id, saved_at, distance):
    trip = lock_trip_for(user, trip_id, organizer=True).trip
    plan = AccommodationPlan.objects.filter(trip=trip, pk=plan_id, saved_at=saved_at).select_related("run").first()
    if plan is None or plan.run.criteria != criteria_snapshot(trip):
        return False
    plan.walking_max_m = distance
    plan.save(update_fields=["walking_max_m"])
    return True
