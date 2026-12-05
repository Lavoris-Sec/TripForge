from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe
from django.views.generic import FormView

from collaboration.services import notify_trip
from providers.cities import city_point
from providers.endpoints import exact_endpoint
from providers.geonames import place_references
from providers.heigit import RoutingUnavailable, directions, geocode
from providers.overpass import nearby_sights
from trips.models import TripRole
from trips.services import lock_trip_for, trip_membership

from . import services
from .forms import DayForm, DealForm, JourneyForm, PlaceForm, StopForm
from .models import ItineraryDay, ItineraryStop, Journey, Place
from .scheduling import propose_stops


def _map_context(markers, route):
    return {"markers": [marker for marker in markers if marker["point"] is not None], "line": route.get("points", [])}


def _render_map(request, template, context):
    response = render(request, template, context)
    # OSM tile requests need the public origin, while private trip paths stay same-origin.
    response["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


@require_safe
@login_required
@never_cache
def journey(request, trip_id):
    membership = trip_membership(request.user, trip_id)
    trip = membership.trip
    model = Journey.objects.filter(trip=trip).first()
    markers = services.journey_markers(trip, model)
    profile = services.JOURNEY_PROFILES.get(trip.transport)
    route = services.current_route(model.route, services.route_signature(profile, markers)) if model else {}
    return _render_map(request, "itineraries/journey.html", {
        "trip": trip, "journey": model, "organizer": membership.role == TripRole.ORGANIZER,
        "map_data": _map_context(markers, route), "route": route,
        "can_route": profile is not None and len(markers) == 2,
        "can_locate": len(markers) < 2 and not trip.is_demo and (
            bool(settings.HEIGIT_API_KEY) or bool(city_point(trip.endpoint("origin")[0]) or city_point(trip.search_city))
        ),
    })


@require_safe
@login_required
def activities(request, trip_id):
    membership = trip_membership(request.user, trip_id)
    trip = membership.trip
    return render(request, "itineraries/activities.html", {
        "trip": trip, "organizer": membership.role == TripRole.ORGANIZER,
        "places": trip.places.all(), "deals": trip.deals.all(),
    })


@require_safe
@login_required
def itinerary(request, trip_id):
    membership = trip_membership(request.user, trip_id)
    return render(request, "itineraries/itinerary.html", {
        "trip": membership.trip, "organizer": membership.role == TripRole.ORGANIZER,
    })


@require_safe
@login_required
@never_cache
def day(request, trip_id, day_id):
    membership = trip_membership(request.user, trip_id)
    model = get_object_or_404(ItineraryDay, pk=day_id, trip_id=trip_id)
    stops = list(model.stops.select_related("place").all())
    markers = services.day_points(model)
    route = services.current_route(model.route, services.route_signature("foot-walking", markers))
    return _render_map(request, "itineraries/day.html", {
        "trip": membership.trip, "day": model, "stops": stops, "route": route,
        "organizer": membership.role == TripRole.ORGANIZER, "map_data": _map_context(markers, route),
        "timeline": services.timeline(stops, services.day_logistics(membership.trip, model)),
        "can_route": 2 <= len(markers) <= 25 and all(marker["point"] is not None for marker in markers),
    })


class OrganizerForm(LoginRequiredMixin, FormView):
    template_name = "itineraries/form.html"
    title = ""
    destination = ""

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            self.trip = trip_membership(request.user, kwargs["trip_id"], organizer=True).trip
        return super().dispatch(request, *args, **kwargs)

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        self.trip = lock_trip_for(request.user, self.trip.pk, organizer=True).trip
        return super().post(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        return super().get_context_data(title=self.title, trip=self.trip, **kwargs)

    def form_valid(self, form):
        model = form.save(commit=False)
        model.trip = self.trip
        model.save()
        notify_trip(self.trip, "План поездки обновлён.", actor=self.request.user)
        return redirect(self.destination, trip_id=self.trip.pk)


class JourneyEditView(OrganizerForm):
    form_class = JourneyForm
    template_name = "itineraries/journey_edit.html"
    title = "Точки и параметры поездки"
    destination = "itineraries:journey"

    def get_form_kwargs(self):
        instance = Journey.objects.filter(trip=self.trip).first()
        return dict(super().get_form_kwargs(), instance=instance)

    def form_valid(self, form):
        for role in ("origin", "destination"):
            if any(f"{role}_{axis}" in form.changed_data for axis in ("latitude", "longitude")):
                if form.cleaned_data.get(f"{role}_latitude") is not None:
                    form.instance.point_sources[role] = {"source": "manual", "precision": "selected"}
                else:
                    form.instance.point_sources.pop(role, None)
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        journey = context["form"].instance
        context["map_data"] = {
            "markers": services.journey_markers(self.trip, journey), "line": [], "editable": True,
            "center": city_point(self.trip.search_city) or city_point(self.trip.endpoint("origin")[0]),
        }
        return context

    def render_to_response(self, context, **response_kwargs):
        response = super().render_to_response(context, **response_kwargs)
        response["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response


class PlaceCreateView(OrganizerForm):
    form_class = PlaceForm
    title = "Добавить место"
    destination = "itineraries:activities"


class PlaceEditView(PlaceCreateView):
    title = "Изменить место"

    def get_form_kwargs(self):
        place = get_object_or_404(self.trip.places, pk=self.kwargs["place_id"])
        return dict(super().get_form_kwargs(), instance=place)

    def form_valid(self, form):
        place = form.instance
        for stop in place.stops.select_related("day"):
            siblings = stop.day.stops.select_related("place").exclude(pk=stop.pk)
            issue = services.validate_stop(stop.day, place, stop.start_time, stop.minutes, siblings)
            if issue:
                form.add_error(None, f"{stop.day.date:%d.%m.%Y}. {issue}")
                return self.form_invalid(form)
        return super().form_valid(form)


class DealImportView(OrganizerForm):
    form_class = DealForm
    title = "Импорт акции Slivki"
    destination = "itineraries:activities"

    def form_valid(self, form):
        if self.trip.deals.filter(source_url=form.cleaned_data["source_url"]).exists():
            form.add_error("source_url", "Эта акция уже есть в поездке.")
            return self.form_invalid(form)
        return super().form_valid(form)


class DayCreateView(OrganizerForm):
    form_class = DayForm
    title = "Добавить день"
    destination = "itineraries:itinerary"

    def get_initial(self):
        return {"date": self.trip.start_date, "start_time": "09:00", "end_time": "18:00"}

    def get_form_kwargs(self):
        return dict(super().get_form_kwargs(), trip=self.trip)

    def form_valid(self, form):
        if self.trip.itinerary_days.filter(date=form.cleaned_data["date"]).exclude(pk=form.instance.pk).exists():
            form.add_error("date", "Этот день уже есть в плане.")
            return self.form_invalid(form)
        return super().form_valid(form)


class DayEditView(DayCreateView):
    title = "Изменить день"

    def get_initial(self):
        return {}

    def get_form_kwargs(self):
        model = get_object_or_404(self.trip.itinerary_days, pk=self.kwargs["day_id"])
        return dict(super().get_form_kwargs(), instance=model)

    def form_valid(self, form):
        model = form.instance
        stops = list(model.stops.select_related("place"))
        for stop in stops:
            others = [other for other in stops if other.pk != stop.pk]
            issue = services.validate_stop(model, stop.place, stop.start_time, stop.minutes, others)
            if issue:
                form.add_error(None, f"{stop.place.name}. {issue}")
                return self.form_invalid(form)
        return super().form_valid(form)


class StopEditView(OrganizerForm):
    form_class = StopForm
    title = "Посещение"

    def get_form_kwargs(self):
        self.day = get_object_or_404(ItineraryDay, trip=self.trip, pk=self.kwargs["day_id"])
        if not self.trip.start_date <= self.day.date <= self.trip.end_date:
            raise Http404
        stop_id = self.kwargs.get("stop_id")
        instance = get_object_or_404(self.day.stops, pk=stop_id) if stop_id else None
        return dict(super().get_form_kwargs(), trip=self.trip, instance=instance)

    def form_valid(self, form):
        stops = self.day.stops.select_related("place").exclude(pk=form.instance.pk)
        issue = services.validate_stop(
            self.day, form.cleaned_data["place"], form.cleaned_data["start_time"],
            form.cleaned_data["minutes"], stops,
        )
        if issue:
            form.add_error(None, issue)
            return self.form_invalid(form)
        model = form.save(commit=False)
        model.day = self.day
        model.save()
        notify_trip(self.trip, "План дня обновлён.", actor=self.request.user)
        return redirect("itineraries:day", trip_id=self.trip.pk, day_id=self.day.pk)


@require_POST
@login_required
@transaction.atomic
def remove_stop(request, trip_id, day_id, stop_id):
    trip = lock_trip_for(request.user, trip_id, organizer=True).trip
    stop = get_object_or_404(ItineraryStop, day__trip=trip, day_id=day_id, pk=stop_id)
    stop.delete()
    notify_trip(trip, "План дня обновлён.", actor=request.user)
    return redirect("itineraries:day", trip_id=trip_id, day_id=day_id)


@require_POST
@login_required
@transaction.atomic
def fill_day(request, trip_id, day_id):
    trip = lock_trip_for(request.user, trip_id, organizer=True).trip
    model = get_object_or_404(ItineraryDay, trip=trip, pk=day_id)
    if not trip.start_date <= model.date <= trip.end_date:
        raise Http404
    stops = list(model.stops.select_related("place"))
    events = services.day_logistics(trip, model)
    suggestions = propose_stops(model, trip.places.all(), stops, trip.interests,
                                reserved=[event["blocked"] for event in events])
    ItineraryStop.objects.bulk_create(
        ItineraryStop(day=model, place=place, start_time=start, minutes=minutes)
        for place, start, minutes in suggestions
    )
    if suggestions:
        notify_trip(trip, "План дня обновлён.", actor=request.user)
    messages.info(request, f"Добавлено посещений: {len(suggestions)}.")
    return redirect("itineraries:day", trip_id=trip_id, day_id=day_id)


def _route_target(trip, day_id):
    if day_id is not None:
        model = get_object_or_404(ItineraryDay, trip=trip, pk=day_id)
        if not trip.start_date <= model.date <= trip.end_date:
            raise Http404
        return model, services.route_signature("foot-walking", services.day_points(model))
    model = get_object_or_404(Journey, trip=trip)
    return model, services.route_signature(services.JOURNEY_PROFILES.get(trip.transport), services.journey_markers(trip, model))


@require_POST
@login_required
def recalculate(request, trip_id, day_id=None):
    trip = trip_membership(request.user, trip_id, organizer=True).trip
    _, signature = _route_target(trip, day_id)
    if day_id is not None:
        response = redirect("itineraries:day", trip_id=trip_id, day_id=day_id)
    else:
        response = redirect("itineraries:journey", trip_id=trip_id)
    try:
        result = directions(signature["profile"], signature["points"])
    except RoutingUnavailable as error:
        messages.warning(request, str(error))
        return response
    with transaction.atomic():
        trip = lock_trip_for(request.user, trip_id, organizer=True).trip
        model, current = _route_target(trip, day_id)
        if current == signature:
            model.route = {**result, "input": signature}
            model.save(update_fields=["route"])
        else:
            messages.warning(request, "Точки изменились. Запустите расчёт ещё раз.")
    return response


@require_POST
@login_required
def locate_journey(request, trip_id):
    trip = trip_membership(request.user, trip_id, organizer=True).trip
    response = redirect("itineraries:journey", trip_id=trip_id)
    if trip.is_demo:
        return response
    journey = Journey.objects.filter(trip=trip).first()
    labels = {role: trip.endpoint(role) for role in ("origin", "destination")}
    matches = {}
    for role, (name, label) in labels.items():
        if journey and services.point(getattr(journey, f"{role}_latitude"), getattr(journey, f"{role}_longitude")):
            continue
        try:
            if label:
                match = exact_endpoint(name, label, locate=geocode)
                if match is None:
                    raise RoutingUnavailable("Уточните точку на карте.")
                (longitude, latitude), source = match
                matches[role] = {"longitude": longitude, "latitude": latitude, "source": source, "precision": "exact"}
            elif settings.HEIGIT_API_KEY:
                matches[role] = {**geocode(name, city_only=True), "source": "HeiGIT", "precision": "city"}
            elif (coordinates := city_point(name)) is not None:
                matches[role] = {"longitude": coordinates[0], "latitude": coordinates[1],
                                 "source": "GeoNames", "precision": "city"}
            else:
                raise RoutingUnavailable("Город отсутствует в локальном справочнике. Укажите его точку на карте.")
        except RoutingUnavailable as error:
            messages.warning(request, f"{name}. {error}")
    if matches:
        with transaction.atomic():
            trip = lock_trip_for(request.user, trip_id, organizer=True).trip
            if any(trip.endpoint(role) != endpoint for role, endpoint in labels.items()):
                messages.warning(request, "Города изменились. Запустите геокодирование ещё раз.")
                return response
            journey, _ = Journey.objects.get_or_create(trip=trip)
            for role, match in matches.items():
                if services.point(getattr(journey, f"{role}_latitude"), getattr(journey, f"{role}_longitude")):
                    continue
                setattr(journey, f"{role}_latitude", match["latitude"])
                setattr(journey, f"{role}_longitude", match["longitude"])
                journey.point_sources[role] = {field: match[field] for field in ("source", "precision")}
                journey.save(update_fields=[f"{role}_latitude", f"{role}_longitude", "point_sources"])
        messages.success(request, "Проверьте найденные точки на карте перед расчётом маршрута.")
    return response


@require_POST
@login_required
def load_sights(request, trip_id):
    trip = trip_membership(request.user, trip_id, organizer=True).trip
    model = Journey.objects.filter(trip=trip).first()
    city, interests = trip.search_city, trip.interests
    coordinates = city_point(city) or (services.point(model.destination_latitude, model.destination_longitude)
                                       if model and not trip.endpoint("destination")[1] else None)
    if trip.is_demo:
        messages.warning(request, "Для живого поиска мест создайте обычную поездку.")
        return redirect("itineraries:activities", trip_id=trip_id)
    try:
        results = nearby_sights(*(coordinates or (None, None)), city=city, interests=interests)
    except RoutingUnavailable as error:
        messages.warning(request, str(error))
        results = []
    if not results:
        results = place_references(city, coordinates, interests=interests)
        messages.info(request, f"Найдено в локальной выгрузке GeoNames: {len(results)}.")
    with transaction.atomic():
        trip = lock_trip_for(request.user, trip_id, organizer=True).trip
        current = Journey.objects.filter(trip=trip).first()
        current_coordinates = city_point(trip.search_city) or (
            services.point(current.destination_latitude, current.destination_longitude)
            if current and not trip.endpoint("destination")[1] else None)
        if current_coordinates != coordinates or (trip.search_city, trip.interests) != (city, interests):
            messages.warning(request, "Параметры поиска изменились. Запустите поиск ещё раз.")
            return redirect("itineraries:activities", trip_id=trip_id)
        for sight in results:
            values = dict(sight)
            identifier = values.pop("external_id")
            source = values.pop("source", "osm")
            Place.objects.get_or_create(trip=trip, source=source, external_id=identifier, defaults=values)
    messages.info(request, f"Обработано мест: {len(results)}.")
    return redirect("itineraries:activities", trip_id=trip_id)
