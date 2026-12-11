"""Generate a draft using provider data and the existing trip services."""

from dataclasses import replace
from datetime import time, timedelta
from decimal import Decimal
from time import monotonic

from django.conf import settings
from django.db import transaction
from django.forms.models import model_to_dict
from django.utils import timezone

from accommodations import housing_index, services as housing
from accommodations.models import AccommodationPlan, SearchRun
from collaboration.services import notify_trip
from itineraries import services as routing
from itineraries.models import Deal, ItineraryDay, ItineraryStop, Journey, Place
from itineraries.scheduling import propose_stops
from itineraries.planning import estimates, logistics
from providers import billing, geoapify
from providers.address import AddressResolver
from providers.cities import city_point
from providers.contracts import Diagnostic, SearchCriteria, SearchResult
from providers.endpoints import exact_endpoint
from providers.fallback import FallbackManager
from providers.geonames import housing_references, place_references
from providers.heigit import RoutingUnavailable, directions, geocode
from providers.http import provider_deadline
from providers.overpass import trip_discovery

from . import intelligence
from .models import MemberStatus, OperatorHeartbeat, PipelineRun, Preference
from .services import lock_trip_for

MAX_DAYS = 14
RUN_TTL = timedelta(minutes=5)
OPERATOR_TTL = timedelta(seconds=8)
NETWORK_SECONDS = 120
ACTIVE_RUNS = (PipelineRun.Status.QUEUED, PipelineRun.Status.RUNNING)


def operator_online():
    return settings.TRIPFORGE_OPERATOR_REFINEMENT_ENABLED and OperatorHeartbeat.objects.filter(
        pk=1, seen_at__gt=timezone.now() - OPERATOR_TTL,
    ).exists()


def _step(run, name, status, detail, source="TripForge"):
    run.stages.append({
        "name": name, "status": status, "detail": detail, "source": source,
        "at": timezone.now().isoformat(),
    })
    PipelineRun.objects.filter(pk=run.pk, status=PipelineRun.Status.RUNNING).update(stages=run.stages)


def _finish(run, status):
    run.status = status
    run.finished_at = timezone.now()
    if (settings.TRIPFORGE_CODEX_REFINEMENT_ENABLED or settings.TRIPFORGE_BRIDGE_REFINEMENT) and status in (PipelineRun.Status.COMPLETE, PipelineRun.Status.PARTIAL):
        run.refinement_status = PipelineRun.RefinementStatus.QUEUED
    run.operator_pending = bool(
        settings.TRIPFORGE_OPERATOR_REFINEMENT_ENABLED
        and status == PipelineRun.Status.PARTIAL and run.trip.search_city
        and run.housing_search_id and not run.housing_search.plans
        and (run.operator_pending or run.trip.memberships.filter(
            status=MemberStatus.ACTIVE, user__is_staff=True, user__is_active=True,
        ).exists())
    )
    PipelineRun.objects.filter(pk=run.pk, status=PipelineRun.Status.RUNNING).update(
        status=status, finished_at=run.finished_at, stages=run.stages,
        housing_search=run.housing_search, budget=run.budget, intelligence=run.intelligence,
        search_stats=run.search_stats,
        refinement_status=run.refinement_status, operator_pending=run.operator_pending,
    )


def _journey_inputs(trip, journey):
    return routing.journey_markers(trip, journey), journey.route if journey else {}


def _trip_inputs(trip):
    return model_to_dict(trip, exclude=["members"])


def _locate(run, trip, journey):
    coordinates = {}
    sources = {}
    search_center = None
    for role in ("origin", "destination"):
        name, label = trip.endpoint(role)
        existing = routing.point(getattr(journey, f"{role}_latitude"), getattr(journey, f"{role}_longitude"))
        if role == "destination":
            search_center = city_point(name) or (existing if not label else None)
        if existing is not None:
            coordinates[role] = existing
            _step(run, f"Координаты. {label or name}", "ok", "Использованы точки поездки.")
            continue
        if label:
            match = exact_endpoint(name, label, locate=geocode)
            if match:
                coordinates[role], source = match
                sources[role] = {"source": source, "precision": "exact"}
                _step(run, f"Координаты. {label}", "ok", "Точная точка найдена.", source)
            else:
                _step(run, f"Координаты. {label}", "warning", "Точка не подтверждена. Укажите её на карте.")
            if role == "destination" and not search_center and name:
                try:
                    center = geocode(name, city_only=True)
                    search_center = [center["longitude"], center["latitude"]]
                except RoutingUnavailable:
                    pass
            continue
        if not name:
            continue
        try:
            match = geocode(name, city_only=True)
            coordinates[role] = [match["longitude"], match["latitude"]]
            sources[role] = {"source": "HeiGIT", "precision": "city"}
            _step(run, f"Координаты. {name}", "ok", "Город найден.", "HeiGIT")
        except RoutingUnavailable as error:
            fallback = city_point(name)
            if fallback is not None:
                coordinates[role] = list(fallback)
                sources[role] = {"source": "GeoNames", "precision": "city"}
            detail = f"{error} " + ("Взята точка из справочника." if fallback else "Укажите точку на карте.")
            _step(run, f"Координаты. {name}", "warning", detail, "HeiGIT / GeoNames")
        if role == "destination":
            search_center = coordinates.get(role)
    return coordinates, search_center, sources


def _geocode_housing(run, result, locator):
    records = [locator.resolve(record)[0] for record in result.records]
    missing = sum(item.latitude is None or item.longitude is None for item in records)
    resolved = sum(value is not None for value in locator.attempted.values())
    _step(run, "Координаты жилья", "warning" if missing else "ok",
          f"Уточнено по адресу: {resolved} из {len(locator.attempted)}. Без координат: {missing}.",
          "Источник / геокодеры")
    return replace(result, records=tuple(records))


def _discover(run, trip, criteria, coordinates, interests, *, continuation):
    if criteria is None:
        _step(run, "Поиск жилья и мест", "warning", "Укажите город назначения, чтобы выполнить поиск.")
        return SearchResult(complete=False), [], intelligence.Discoveries(SearchResult())
    group = 5 <= criteria.guests <= 10
    locator = AddressResolver(locate=geocode, max_addresses=10 if group else 6, max_photon=5 if group else 2)
    fallback = FallbackManager(attempts=4, seconds=12)
    seed = housing_index.reusable_offers(trip)
    saved_places = list(trip.places.all()[:30]) if continuation else []
    saved_discounts = continuation and routing.trip_deals(trip).exists()
    has_hours = bool(saved_places) and all(place.open_from and place.open_until for place in saved_places)
    plan_exists = AccommodationPlan.objects.filter(trip=trip, demo=False, run__criteria=housing.criteria_snapshot(trip)).exists()
    previous = SearchRun.objects.filter(trip=trip, demo=False).first() if continuation and plan_exists else None
    ready = bool(previous and previous.criteria == housing.criteria_snapshot(trip) and sum(
        snapshot["verified_availability"] and not snapshot["estimated_price"] and not snapshot["quote_expired"]
        for snapshot in (housing.dated_snapshot(plan, timezone.now()) for plan in previous.plans)
    ) >= intelligence.MODE_TARGETS[run.search_mode])
    web = intelligence.discover(trip, criteria, locator=locator, mode=run.search_mode, continuation=continuation,
                                seed=seed, seek_activities=not (saved_discounts and has_hours), seek_housing=not ready)
    try:
        if ready and has_hours:
            result, sights = SearchResult(), []
        else:
            result, sights = trip_discovery(criteria, coordinates, interests)
    except RoutingUnavailable as error:
        result = SearchResult(diagnostics=(Diagnostic("osm", "unavailable", str(error)),), complete=False)
        sights = []
    result = replace(result, records=(*web.housing.records, *result.records),
                     diagnostics=(*web.housing.diagnostics, *result.diagnostics))
    for diagnostic in result.diagnostics:
        _step(run, "Поиск жилья", "ok" if diagnostic.code == "ok" else "warning",
              diagnostic.message, diagnostic.source)
    web_plans = web.stats.get("combinations")
    if not plan_exists and (not result.records or web_plans == 0):
        references = ()
        if coordinates and billing.enabled("geoapify"):
            references = fallback.attempt("housing", "Geoapify", lambda: geoapify.nearby(
                criteria.city, coordinates, housing=True,
            )) or ()
        local = fallback.attempt("housing", "GeoNames", lambda: housing_references(criteria.city, coordinates)) or ()
        references = tuple({item.source_url: item for item in (*result.references, *local, *references)}.values())
        result = replace(
            result, references=references,
            diagnostics=(*result.diagnostics, Diagnostic("geonames", "snapshot", f"Объектов: {len(references)}.")),
        )
        _step(run, "Резервный поиск жилья", "warning",
              f"Справочных объектов без тарифов на даты поездки: {len(references)}.", "Geoapify / GeoNames")
    located = any(routing.point(place.get("latitude"), place.get("longitude")) for place in (*sights, *web.places))
    located = located or any(place.latitude is not None and place.longitude is not None for place in saved_places)
    if not located:
        mapped = []
        if coordinates and billing.enabled("geoapify"):
            categories = {"музе": "entertainment.museum", "парк": "leisure.park", "кафе": "catering.cafe",
                          "ресторан": "catering.restaurant"}
            category = next((value for word, value in categories.items() if word in interests.casefold()), None)
            mapped = fallback.attempt("activities", "Geoapify", lambda: geoapify.nearby(
                criteria.city, coordinates, category=category,
            )) or []
        mapped = mapped or fallback.attempt("activities", "GeoNames", lambda: place_references(
            criteria.city, coordinates, interests=interests,
        )) or []
        detail = f"Мест из резервных источников: {len(mapped)}."
        if not mapped and interests.strip():
            mapped = fallback.attempt("activities_unfiltered", "GeoNames", lambda: place_references(
                criteria.city, coordinates,
            )) or []
            detail = f"Совпадений с интересами нет. Других мест поблизости: {len(mapped)}."
        sights = [*sights, *mapped]
        _step(run, "Поиск мест", "ok" if mapped else "warning", detail, "Geoapify / GeoNames")
    else:
        _step(run, "Поиск мест", "ok", f"Мест: {len(sights)}.", "OpenStreetMap")
    _step(run, "Скидки", "ok" if web.deals or saved_discounts else "warning",
          f"Новых акций со сроком окончания не раньше даты выезда: {len(web.deals)}.", "Поисковые источники")
    missing_new_hours = any(place.get("open_from") is None or place.get("open_until") is None
                            for place in (*sights, *web.places))
    if missing_new_hours or (saved_places and not has_hours):
        _step(run, "Часы работы", "warning", "На карточке доступен отдельный запрос для проверки часов у источника.")
    return _geocode_housing(run, result, locator), [*sights, *web.places], web


def _route(run, trip, journey, coordinates):
    profile = routing.JOURNEY_PROFILES.get(trip.transport)
    if profile is None or len(coordinates) < 2:
        _step(run, "Маршрут", "warning", "Для расчёта нужны две точки и автомобиль или велосипед.", "HeiGIT")
        return
    markers = [{"point": coordinates[key]} for key in ("origin", "destination")]
    signature = routing.route_signature(profile, markers)
    if routing.current_route(journey.route, signature):
        _step(run, "Маршрут", "ok", "Использован сохранённый маршрут.", "HeiGIT")
        return
    try:
        route = directions(profile, signature["points"])
    except RoutingUnavailable as error:
        route = FallbackManager(attempts=1, seconds=7).attempt(
            "route", "Geoapify", lambda: geoapify.directions(profile, signature["points"]),
        ) if billing.enabled("geoapify") else None
        if route is None:
            _step(run, "Маршрут", "warning", str(error), "HeiGIT / Geoapify")
            return
    _step(run, "Маршрут", "ok", f"Длина маршрута: {route['meters']} м.", route.get("source", "HeiGIT"))
    return {**route, "input": signature}


def _schedule(trip, sights, interests, housing_total, *, journey, route, has_housing, expenses):
    for sight in sights:
        values = dict(sight)
        identifier = values.pop("external_id")
        source = values.pop("source", "osm")
        Place.objects.get_or_create(trip=trip, source=source, external_id=identifier, defaults=values)
    places = list(trip.places.all())
    span = (trip.end_date - trip.start_date).days + 1
    days = []
    for offset in range(min(span, MAX_DAYS)):
        date = trip.start_date + timedelta(days=offset)
        day, _ = ItineraryDay.objects.get_or_create(
            trip=trip, date=date, defaults={"start_time": time(10), "end_time": time(18)},
        )
        days.append(day)
    stops = list(ItineraryStop.objects.filter(day__in=days).select_related("place"))
    used = {stop.place_id for stop in stops}
    known_cost = sum((stop.place.cost or Decimal(0) for stop in stops), Decimal(0))
    for day in days:
        existing = [stop for stop in stops if stop.day_id == day.pk]
        # A manual daily limit remains an upper bound. An empty price is recorded separately.
        remaining = max(Decimal(0), trip.total_budget - housing_total - known_cost - expenses)
        daily_known = sum((stop.place.cost or Decimal(0) for stop in existing), Decimal(0))
        day.budget = min(day.budget, remaining + daily_known) if day.budget is not None else remaining + daily_known
        options = [place for place in places if place.pk not in used]
        events = logistics(trip, day, route, journey, housing=has_housing)
        for place, start, minutes in propose_stops(day, options, existing, interests, allow_unknown_cost=True,
                                                   reserved=[event["blocked"] for event in events]):
            stops.append(ItineraryStop.objects.create(day=day, place=place, start_time=start, minutes=minutes))
            known_cost += place.cost or Decimal(0)
            used.add(place.pk)
    return span, days, stops, known_cost


@transaction.atomic
def _store(run, user, trip_snapshot, journey_inputs, coordinates, sources, route, result, sights, interests, web):
    trip = lock_trip_for(user, run.trip_id, organizer=True).trip
    journey = Journey.objects.filter(trip=trip).first()
    run.refresh_from_db()
    if run.status != PipelineRun.Status.RUNNING:
        return
    if _trip_inputs(trip) != trip_snapshot or _journey_inputs(trip, journey) != journey_inputs:
        _step(run, "Сохранение", "error", "Параметры или маршрут изменились. Запустите формирование снова.")
        _finish(run, PipelineRun.Status.FAILED)
        return
    journey = journey or Journey(trip=trip)
    for role, (longitude, latitude) in coordinates.items():
        setattr(journey, f"{role}_longitude", longitude)
        setattr(journey, f"{role}_latitude", latitude)
    journey.point_sources.update(sources)
    if route is not None:
        journey.route = route
    if coordinates or route is not None:
        journey.save()

    run.intelligence = list(web.cards)
    run.search_stats = web.stats
    for deal in web.deals:
        stored, created = Deal.objects.get_or_create(trip=trip, source_url=deal["source_url"],
                                                     defaults={**deal, "source": "web"})
        if not created and stored.source == "web":
            Deal.objects.filter(pk=stored.pk).update(**deal)
    run.housing_search = housing.run_search(user, trip.pk, demo=False, source_result=result, continuation=True)
    plan = AccommodationPlan.objects.filter(trip=trip).select_related("run").first()
    if plan is not None and (plan.demo or plan.run.criteria != housing.criteria_snapshot(trip)):
        plan = None
    if plan is None and run.housing_search.plans:
        choices = list(enumerate(run.housing_search.plans))
        preferred = min(choices, key=lambda pair: (
            not (pair[1]["verified_availability"] and not pair[1]["estimated_price"]),
            5 <= trip.planned_guests <= 10 and run.search_mode != PipelineRun.Mode.FAST and len(pair[1]["items"]) < 2,
            "balanced" not in pair[1]["labels"], pair[0],
        ))[0]
        plan = housing.save_plan(user, trip.pk, run.housing_search.pk, preferred, notify=False)
    _step(run, "Комбинации жилья", "ok" if plan else "warning",
          f"Подходящих комбинаций: {len(run.housing_search.plans)}. "
          + ("Выбор сохранён." if plan else "Тарифов с нужной вместимостью и бюджетом не найдено."))
    if run.housing_search.timed_out or run.housing_search.limited:
        _step(run, "Охват поиска", "warning", "Подбор достиг лимита времени или числа вариантов.")
    housing_total = plan.total if plan else Decimal(0)
    active_route = routing.journey_route(trip, journey)
    estimate = estimates(trip, active_route)
    manual = dict(trip.budget_lines.values_list("category", "amount"))
    expenses = sum((manual.get(category, estimate[key]) or Decimal(0)
                    for category, key in (("transport", "fuel"), ("food", "food"))), Decimal(0))
    span, days, stops, known_cost = _schedule(trip, sights, interests, housing_total, journey=journey,
                                             route=active_route, has_housing=plan is not None, expenses=expenses)
    unknown_hours = sum(stop.place.open_from is None or stop.place.open_until is None for stop in stops)
    _step(run, "План по дням", "ok" if stops and len(days) == span and not unknown_hours else "warning",
          f"Дней: {len(days)} из {span}. Посещений: {len(stops)}. Требуют проверки часов работы: {unknown_hours}.")
    has_activity_cost = any(stop.place.cost is not None for stop in stops)
    run.budget = {
        "group": str(trip.total_budget), "housing": str(housing_total) if plan else None,
        "housing_estimated": plan.estimated_price if plan else None,
        "activities": str(known_cost) if has_activity_cost else None,
        "known_total": f"{housing_total + known_cost:.2f}" if plan or has_activity_cost else None,
        "unknown_activities": sum(stop.place.cost is None for stop in stops),
        "fuel_estimate": str(estimate["fuel"]) if estimate["fuel"] is not None else None,
        "food_estimate": str(estimate["food"]) if estimate["food"] is not None else None,
    }
    _step(run, "Предварительный бюджет", "warning", "Стоимость транспорта и питания требует отдельной проверки.")
    notify_trip(trip, "Черновик поездки сформирован. Откройте страницу поездки для проверки.", actor=user)
    _step(run, "Уведомления", "ok", "Уведомления участников созданы. Связанные аккаунты получат их через запущенного бота.")
    _finish(run, PipelineRun.Status.PARTIAL if any(s["status"] == "warning" for s in run.stages)
            else PipelineRun.Status.COMPLETE)


def _new_run(trip, user, mode, continuation, *, queued):
    previous = trip.pipeline_runs.filter(status__in=ACTIVE_RUNS).first()
    now = timezone.now()
    if previous:
        waiting_offline = previous.status == PipelineRun.Status.QUEUED and not queued
        if previous.started_at > now - RUN_TTL and not waiting_offline:
            return previous, False
        PipelineRun.objects.filter(pk=previous.pk, status__in=ACTIVE_RUNS).update(
            status=PipelineRun.Status.FAILED, finished_at=now, operator_pending=False,
        )
    run = PipelineRun.objects.create(
        trip=trip, requested_by=user, search_mode=mode, continuation_requested=continuation,
        status=PipelineRun.Status.QUEUED if queued else PipelineRun.Status.RUNNING,
        operator_pending=bool(queued and trip.search_city),
    )
    return run, True


def request_generation(user, trip_id, **options):
    from providers.ai import bridge_allowed

    use_bridge = bridge_allowed()
    if not use_bridge and not operator_online():
        return generate(user, trip_id, **options)
    mode = options.get("mode", PipelineRun.Mode.BALANCED)
    if mode not in PipelineRun.Mode.values:
        raise ValueError("Неизвестный режим поиска жилья.")
    with transaction.atomic():
        trip = lock_trip_for(user, trip_id, organizer=True).trip
        if trip.is_demo:
            raise ValueError("Для автоматического поиска создайте обычную поездку.")
        run, _ = _new_run(trip, user, mode, options.get("continuation", False), queued=True)
        if use_bridge:
            from .background import kick

            transaction.on_commit(kick)
        return run


def generate(user, trip_id, *, mode=PipelineRun.Mode.BALANCED, continuation=False, queued_run_id=None):
    if mode not in PipelineRun.Mode.values:
        raise ValueError("Неизвестный режим поиска жилья.")
    with transaction.atomic():
        trip = lock_trip_for(user, trip_id, organizer=True).trip
        if trip.is_demo:
            raise ValueError("Для автоматического поиска создайте обычную поездку.")
        if queued_run_id is not None:
            run = trip.pipeline_runs.filter(
                pk=queued_run_id, requested_by=user, status=PipelineRun.Status.QUEUED,
            ).first()
            if run is None:
                return None
            mode, continuation = run.search_mode, run.continuation_requested
            run.status, run.started_at = PipelineRun.Status.RUNNING, timezone.now()
            run.save(update_fields=["status", "started_at"])
        else:
            run, created = _new_run(trip, user, mode, continuation, queued=False)
            if not created:
                return run
        trip_snapshot = _trip_inputs(trip)
        old_journey = Journey.objects.filter(trip=trip).first()
        journey_inputs = _journey_inputs(trip, old_journey)
    try:
        criteria = (SearchCriteria(trip.search_city, trip.start_date, trip.end_date, trip.planned_guests)
                    if trip.search_city else None)
        if trip.housing_budget > trip.total_budget:
            raise ValueError("Бюджет жилья превышает общий бюджет группы.")
    except ValueError as error:
        _step(run, "Проверка поездки", "error", str(error))
        _finish(run, PipelineRun.Status.FAILED)
        return run
    _step(run, "Проверка поездки", "ok", "Город, даты, бюджет и численность группы проверены.")
    interests = " ".join((trip.interests, *Preference.objects.filter(
        membership__trip=trip, membership__status=MemberStatus.ACTIVE,
    ).values_list("interests", flat=True)))
    journey = old_journey or Journey(trip=trip)
    previous_deadline = provider_deadline.get()
    deadline = monotonic() + NETWORK_SECONDS
    deadline_token = provider_deadline.set(min(previous_deadline, deadline) if previous_deadline is not None else deadline)
    try:
        coordinates, search_center, sources = _locate(run, trip, journey)
        route = _route(run, trip, journey, coordinates)
        result, sights, web = _discover(run, trip, criteria, search_center, interests,
                                        continuation=continuation)
        _store(run, user, trip_snapshot, journey_inputs, coordinates, sources, route, result, sights, interests, web)
    except Exception:
        run.refresh_from_db()
        if run.status == PipelineRun.Status.RUNNING:
            _step(run, "Сохранение", "error", "Выполнение прервано. Проверьте состояние поездки и повторите запуск.")
            _finish(run, PipelineRun.Status.FAILED)
        raise
    finally:
        provider_deadline.reset(deadline_token)
    return run
