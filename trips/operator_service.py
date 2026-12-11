"""Shared operator prompt and import logic for the web and local desktop surfaces."""

import json
from urllib.parse import urlsplit, urlunsplit

from django.db import transaction
from django.db.models import F, OuterRef, Subquery
from django.http import Http404

from accommodations.models import AccommodationPlan, SourceListing
from accommodations.services import criteria_snapshot, run_search
from itineraries.models import Deal, Place
from providers.address import _address_parts
from providers.contracts import WEB_SOURCES, Diagnostic, SearchCriteria, SearchResult
from providers.manual_reserve import parse_items
from providers.prompts import manual_search_prompt

from .housing_links import source_link
from .models import MemberStatus, PipelineRun, Trip, TripRole

ACTIVE = (PipelineRun.Status.QUEUED, PipelineRun.Status.RUNNING)


def draft_snapshot(trip, run):
    return {
        "trip": trip.pk, "run": run.pk if run else None,
        "housing_search": run.housing_search_id if run else None, "criteria": criteria_snapshot(trip),
    }


def _criteria(trip):
    return SearchCriteria(trip.search_city, trip.start_date, trip.end_date, trip.planned_guests)


def response_context(trip, topic):
    criteria = _criteria(trip)
    latest = trip.pipeline_runs.first()
    counts = {
        "комбинация жилья": AccommodationPlan.objects.filter(
            trip=trip, demo=False, run__criteria=criteria_snapshot(trip),
        ).exists() or bool(latest and latest.housing_search and latest.housing_search.plans),
        "места": trip.places.count(),
        "подтверждённые по сроку скидки": trip.deals.filter(valid_until__gte=trip.end_date).count(),
    }
    known_links = []
    if topic in {"price", "coordinates", "housing"}:
        offers = trip.source_listings.filter(city_key=criteria.city.casefold(), source__in=WEB_SOURCES | {"osm"})
        if topic == "coordinates":
            offers = offers.filter(latitude=None, longitude=None)
        for url in offers.order_by("-fetched_at").values_list("source_url", flat=True)[:3]:
            parts = urlsplit(url)
            known_links.append(urlunsplit((parts.scheme, parts.netloc, parts.path, "", "")))
    task, instruction = manual_search_prompt(criteria, topic, counts, known_links)
    if topic in {"housing", "price"}:
        task["лимит жилья на весь период, BYN"] = str(trip.housing_budget)
    return f"{json.dumps(task, ensure_ascii=False, indent=2)}\n\n{instruction}"


@transaction.atomic
def apply_response(trip, run, text):
    """Run engine writes as the trip's active organizer after caller authorization."""
    organizer = trip.memberships.filter(role=TripRole.ORGANIZER, status=MemberStatus.ACTIVE,
                                        user__is_active=True).select_related("user").first()
    if organizer is None:
        raise Http404
    criteria = _criteria(trip)
    records, places, deals, coordinates, references, rejected = parse_items(text, criteria)
    links = []
    for index, url, reason in references:
        link = source_link(url) if run else None
        if link:
            links.append(link)
            rejected.append((index, f"ссылка сохранена справочно. {reason}"))
        else:
            rejected.append((index, f"{reason}; ссылка не сохранена: требуется поддерживаемая страница источника"))
    updated_coordinates = 0
    for index, url, address, lat, lon in coordinates:
        item = SourceListing.objects.filter(trip=trip, city_key=criteria.city.casefold(),
                                            source_url=url, latitude=None, longitude=None).first()
        if item and item.address and _address_parts(item.address, criteria.city) == _address_parts(address, criteria.city):
            item.latitude, item.longitude = lat, lon
            item.save(update_fields=["latitude", "longitude"])
            updated_coordinates += 1
        else:
            rejected.append((index, "координаты не совпали с адресом сохранённого объекта"))
    notes = [f"№{index}: {reason}" for index, reason in sorted(rejected)]
    if not (records or places or deals or updated_coordinates or links):
        raise ValueError("\n".join(notes[:4]) or "Нет строк для сохранения.")
    for values in places:
        saved = Place.objects.filter(trip=trip, source_url=values["source_url"]).first()
        if saved:
            fill_missing_hours(saved, values.get("open_from"), values.get("open_until"))
        else:
            Place.objects.get_or_create(trip=trip, source=values.pop("source"),
                                        external_id=values.pop("external_id"), defaults=values)
    for deal in deals:
        Deal.objects.get_or_create(trip=trip, source_url=deal["source_url"], defaults=deal)
    if records or updated_coordinates:
        housing_search = run_search(
            organizer.user, trip.pk, demo=False, continuation=True,
            source_result=SearchResult(records=tuple(records), diagnostics=(
                Diagnostic("Проверка источников", "ok", "Сведения сверены по первоисточнику."),
            )),
        )
        if run:
            run.housing_search = housing_search
            if run.operator_pending and housing_search.plans:
                run.refinement_status = PipelineRun.RefinementStatus.COMPLETE
            run.operator_pending = bool(run.operator_pending and not housing_search.plans)
            run.refinement.pop("housing_choice", None)
            run.save(update_fields=["housing_search", "operator_pending", "refinement_status", "refinement"])
    if links:
        saved = run.refinement.get("operator_sources", [])
        run.refinement["operator_sources"] = list({item["url"]: item for item in [*saved, *links]}.values())[:24]
        run.operator_pending = False
        run.refinement_status = PipelineRun.RefinementStatus.COMPLETE
        run.save(update_fields=["refinement", "operator_pending", "refinement_status"])
    return notes


def fill_missing_hours(place, opening, closing):
    if not opening or not closing:
        return False
    proposed = {"open_from": opening, "open_until": closing}
    missing = []
    for field, value in proposed.items():
        existing = getattr(place, field)
        if existing and str(existing)[:5] != str(value)[:5]:
            return False
        if existing is None:
            missing.append(field)
    if not missing:
        return False
    for field in missing:
        setattr(place, field, proposed[field])
    place.save(update_fields=missing)
    return True


def pending_requests():
    latest = PipelineRun.objects.filter(trip_id=OuterRef("trip_id")).values("pk")[:1]
    return PipelineRun.objects.filter(
        pk=Subquery(latest), operator_pending=True, trip__is_demo=False,
        requested_by__is_active=True, trip__memberships__role=TripRole.ORGANIZER,
        trip__memberships__status=MemberStatus.ACTIVE, trip__memberships__user_id=F("requested_by_id"),
    ).exclude(status=PipelineRun.Status.FAILED).select_related("trip").order_by("started_at")[:30]


@transaction.atomic
def submit_desktop(run_id, snapshot, text, *, verified, dismiss=False):
    target = PipelineRun.objects.filter(pk=run_id).values("trip_id", "requested_by_id").first()
    if not target:
        raise ValueError("Задача больше недоступна.")
    trip = Trip.objects.select_for_update().filter(pk=target["trip_id"], is_demo=False).first()
    if trip is None or not trip.memberships.filter(
        user_id=target["requested_by_id"], user__is_active=True, role=TripRole.ORGANIZER, status=MemberStatus.ACTIVE,
    ).exists():
        raise ValueError("Задача больше недоступна.")
    run = trip.pipeline_runs.first()
    if not run or run.pk != run_id or not run.operator_pending:
        raise ValueError("Черновик изменился или задача завершена. Вставленный ответ сохранён.")
    if run.status in ACTIVE:
        raise ValueError("Дождитесь предварительного расчёта. Ответ можно оставить в окне.")
    if draft_snapshot(trip, run)["criteria"] != snapshot["criteria"]:
        raise ValueError("Параметры поездки изменились. Возьмите актуальный запрос.")
    if dismiss:
        run.operator_pending = False
        run.save(update_fields=["operator_pending"])
        return [], False
    if not verified or not text.strip() or len(text) > 16000:
        raise ValueError("Проверьте источники и вставьте JSON длиной до 16 000 символов.")
    return apply_response(trip, run, text), run.operator_pending
