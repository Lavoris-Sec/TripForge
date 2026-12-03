"""Organizer-only tools to supplement an existing draft without running it again."""

import json
from urllib.parse import urlencode
from urllib.parse import urlsplit, urlunsplit

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from django.views.generic import FormView

from accommodations.models import AccommodationPlan, SourceListing
from accommodations.services import criteria_snapshot, run_search
from itineraries.models import Deal, Place
from providers.contracts import WEB_SOURCES, Diagnostic, SearchCriteria, SearchResult
from providers.address import _address_parts
from providers.fallback import FallbackManager
from providers.heigit import RoutingUnavailable
from providers.manual_reserve import parse_items
from providers.overpass import known_opening_hours
from providers.prompts import MANUAL_TOPICS, manual_search_prompt

from .services import lock_trip_for, trip_membership

LABELS = {
    "housing": "Жильё", "price": "Тариф и вместимость", "coordinates": "Адреса и координаты",
    "activities": "Места и часы работы", "deals": "Действующие скидки",
}


class ReserveForm(forms.Form):
    source_notes = forms.CharField(label="JSON с проверенными сведениями", widget=forms.Textarea(attrs={"rows": 9}),
                                   max_length=16000)
    verified = forms.BooleanField(label="Я сверил сведения и фрагменты на страницах первоисточников")


@method_decorator(never_cache, name="dispatch")
class ManualReserveView(LoginRequiredMixin, FormView):
    template_name = "trips/manual_reserve.html"
    form_class = ReserveForm

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.trip = trip_membership(request.user, kwargs["pk"], organizer=True).trip
        if self.trip.is_demo or not self.trip.search_city:
            raise Http404
        self.criteria = SearchCriteria(self.trip.search_city, self.trip.start_date, self.trip.end_date,
                                       self.trip.planned_guests)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        topic = self.request.GET.get("topic", "housing")
        topic = topic if topic in MANUAL_TOPICS else "housing"
        counts = {
            "комбинация жилья": AccommodationPlan.objects.filter(
                trip=self.trip, demo=False, run__criteria=criteria_snapshot(self.trip),
            ).exists(),
            "места": self.trip.places.count(),
            "подтверждённые по сроку скидки": self.trip.deals.filter(valid_until__gte=self.trip.end_date).count(),
        }
        known_links = []
        if topic in {"price", "coordinates", "housing"}:
            offers = self.trip.source_listings.filter(city_key=self.criteria.city.casefold(), source__in=WEB_SOURCES | {"osm"})
            if topic == "coordinates":
                offers = offers.filter(latitude=None, longitude=None)
            for url in offers.order_by("-fetched_at").values_list("source_url", flat=True)[:3]:
                parts = urlsplit(url)
                known_links.append(urlunsplit((parts.scheme, parts.netloc, parts.path, "", "")))
        task, instruction = manual_search_prompt(self.criteria, topic, counts, known_links)
        return super().get_context_data(
            trip=self.trip, topics=LABELS.items(), active_label=LABELS[topic],
            prompt=f"{json.dumps(task, ensure_ascii=False, indent=2)}\n\n{instruction}",
            google_url="https://www.google.com/search?" + urlencode({
                "udm": "50", "q": f"{self.criteria.city} {MANUAL_TOPICS[topic]} {self.criteria.check_in:%d.%m.%Y}",
            }), **kwargs,
        )

    @transaction.atomic
    def form_valid(self, form):
        trip = lock_trip_for(self.request.user, self.trip.pk, organizer=True).trip
        if criteria_snapshot(trip) != criteria_snapshot(self.trip):
            form.add_error(None, "Параметры поездки изменились. Откройте резервную форму заново.")
            return self.form_invalid(form)
        try:
            records, places, deals, coordinates, rejected = parse_items(form.cleaned_data["source_notes"], self.criteria)
        except ValueError as error:
            form.add_error("source_notes", str(error))
            return self.form_invalid(form)
        updated_coordinates = 0
        for index, url, address, lat, lon in coordinates:
            item = SourceListing.objects.filter(trip=trip, city_key=self.criteria.city.casefold(),
                                                source_url=url, latitude=None, longitude=None).first()
            if item and item.address and _address_parts(item.address, self.criteria.city) == _address_parts(
                address, self.criteria.city,
            ):
                item.latitude, item.longitude = lat, lon
                item.save(update_fields=["latitude", "longitude"])
                updated_coordinates += 1
            else:
                rejected.append(index)
        if not (records or places or deals or updated_coordinates):
            form.add_error("source_notes", "Нет записей с достаточными сведениями из первоисточника.")
            return self.form_invalid(form)
        for values in places:
            saved = Place.objects.filter(trip=trip, source_url=values["source_url"]).first()
            if saved:
                _fill_missing_hours(saved, values.get("open_from"), values.get("open_until"))
            else:
                Place.objects.get_or_create(trip=trip, source=values.pop("source"),
                                            external_id=values.pop("external_id"), defaults=values)
        for deal in deals:
            Deal.objects.get_or_create(trip=trip, source_url=deal["source_url"], defaults=deal)
        if records or updated_coordinates:
            run_search(
                self.request.user, trip.pk, demo=False, continuation=True,
                source_result=SearchResult(records=tuple(records), diagnostics=(
                    Diagnostic("Ручной резерв", "ok", "Сведения проверены организатором по первоисточнику."),
                )),
            )
        if rejected:
            messages.warning(self.request, "Записи с недостаточным подтверждением пропущены: "
                             + ", ".join(map(str, rejected)))
        messages.success(self.request, "Черновик дополнен проверенными сведениями.")
        return redirect("trips:detail", pk=trip.pk)


def _fill_missing_hours(place, opening, closing):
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


@login_required
@require_POST
def refresh_hours(request, pk):
    trip = trip_membership(request.user, pk, organizer=True).trip
    if trip.is_demo:
        raise Http404
    candidates = trip.places.filter(Q(open_from=None) | Q(open_until=None), source="osm").exclude(external_id=None)
    ids = list(candidates.values_list("external_id", flat=True)[:3])
    fallback = FallbackManager(attempts=1, seconds=6)
    hours = fallback.attempt("hours", "Overpass", lambda: known_opening_hours(ids),
                             errors=(RoutingUnavailable,)) if ids else None
    changed = 0
    if hours:
        with transaction.atomic():
            lock_trip_for(request.user, pk, organizer=True)
            for place in candidates.filter(external_id__in=hours):
                changed += _fill_missing_hours(place, *hours[place.external_id])
    if changed:
        messages.success(request, f"Уточнено мест: {changed}.")
    else:
        messages.info(request, "Подтверждённые часы пока не найдены. Проверьте первоисточник.")
    return redirect("trips:detail", pk=pk)
