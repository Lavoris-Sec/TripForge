from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.paginator import Paginator
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe
from django.views.generic import FormView

from providers.brave import discover_links
from providers.contracts import SearchCriteria
from providers.contracts import Diagnostic, SearchResult
from providers.geonames import housing_references
from providers.heigit import RoutingUnavailable, geocode, walking_diameter
from providers.overpass import OpenStreetMapHousing
from providers.search import ProviderUnavailable
from trips.models import TripRole
from trips.services import lock_trip_for, trip_membership

from . import services
from .forms import CoordinatesForm, HousingSearchForm, ListingImportForm, ListingPhotoForm, VerifiedOfferForm
from .models import AccommodationPlan, SearchRun, SourceListing
from .presentation import listing_photos, plan_cards

RECOMMENDATIONS = {"economy": "Экономный", "balanced": "Сбалансированный", "comfort": "Комфортный"}


@never_cache
@login_required
@require_safe
def housing(request, trip_id):
    membership = trip_membership(request.user, trip_id)
    trip = membership.trip
    plan = AccommodationPlan.objects.filter(trip=trip).select_related("run").first()
    offers = Paginator(trip.source_listings.order_by("-fetched_at", "pk"), 25).get_page(request.GET.get("page"))
    stale = plan is not None and plan.run.criteria != services.criteria_snapshot(trip)
    cards = []
    if plan:
        rows = [{**item.snapshot, "cost": str(item.cost), "guests": item.guests} for item in plan.items.all()]
        snapshot = services.dated_snapshot({"items": rows, "estimated_price": plan.estimated_price,
                                           "verified_availability": plan.verified_availability}, timezone.now())
        cards = plan_cards(snapshot["items"], trip, criteria=plan.run.criteria)
    return render(request, "accommodations/housing.html", {
        "trip": trip, "organizer": membership.role == TripRole.ORGANIZER,
        "offers": offers, "search_form": HousingSearchForm(),
        "plan": plan, "stale_plan": stale, "housing_cards": cards,
        "can_walk": plan is not None and not plan.demo and not stale and bool(services.walking_points(plan)),
        "last_run": trip.housing_searches.order_by("-pk").first(),
        "online_enabled": not trip.is_demo,
        "brave_enabled": bool(settings.BRAVE_SEARCH_API_KEY) and not trip.is_demo,
    })


class ListingImportView(LoginRequiredMixin, FormView):
    template_name = "accommodations/import.html"
    form_class = ListingImportForm

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            self.trip = trip_membership(request.user, kwargs["trip_id"], organizer=True).trip
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        return super().get_context_data(trip=self.trip, **kwargs)

    def form_valid(self, form):
        result = form.cleaned_data["file"]
        written = services.store_import(self.request.user, self.trip.pk, result)
        messages.success(self.request, f"Сохранено предложений: {written}.")
        for issue in result.diagnostics[:10]:
            messages.warning(self.request, f"Запись {issue.row}. {issue.message}")
        extra = len(result.diagnostics) - 10
        if extra > 0:
            messages.warning(self.request, f"Оставшиеся замечания: {extra}.")
        if written < len(result.records):
            messages.warning(self.request, "Часть записей пропущена из-за конфликта с сохранёнными предложениями.")
        return redirect("accommodations:housing", trip_id=self.trip.pk)


class VerifiedOfferView(ListingImportView):
    template_name = "accommodations/offer.html"
    form_class = VerifiedOfferForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "city": self.trip.search_city}

    def get_initial(self):
        run_id = self.kwargs.get("run_id")
        if run_id is None:
            return {}
        run = get_object_or_404(SearchRun, pk=run_id, trip=self.trip)
        if run.criteria != services.criteria_snapshot(self.trip):
            return {}
        index = self.kwargs["index"]
        if index >= len(run.source_references):
            return {}
        reference = run.source_references[index]
        return {field: reference[field] for field in ("title", "source_url", "address", "latitude", "longitude", "type")}

    def form_valid(self, form):
        written = services.store_import(self.request.user, self.trip.pk, form.result)
        if written:
            messages.success(self.request, "Предложение сохранено. Можно пересчитать варианты размещения.")
        else:
            messages.warning(self.request, "Ссылка совпала с предложением другого источника.")
        return redirect("accommodations:housing", trip_id=self.trip.pk)


class ListingPhotoView(ListingImportView):
    template_name = "accommodations/photo.html"
    form_class = ListingPhotoForm

    def get_initial(self):
        offer = get_object_or_404(self.trip.source_listings, pk=self.kwargs["listing_id"])
        return {"photo_url": offer.photo_url, "photo_permission": bool(offer.photo_url)}

    @transaction.atomic
    def form_valid(self, form):
        trip = lock_trip_for(self.request.user, self.trip.pk, organizer=True).trip
        offer = get_object_or_404(trip.source_listings, pk=self.kwargs["listing_id"])
        offer.photo_url = form.cleaned_data["photo_url"]
        offer.save(update_fields=["photo_url"])
        return redirect("accommodations:housing", trip_id=trip.pk)


@login_required
@require_POST
def search(request, trip_id):
    trip_membership(request.user, trip_id, organizer=True)
    form = HousingSearchForm(request.POST)
    if form.is_valid():
        run = services.run_search(request.user, trip_id, demo=form.cleaned_data["demo"])
        return redirect("accommodations:results", trip_id=trip_id, run_id=run.pk)
    return redirect("accommodations:housing", trip_id=trip_id)


@login_required
@require_POST
def search_online(request, trip_id):
    trip = trip_membership(request.user, trip_id, organizer=True).trip
    if trip.is_demo:
        messages.warning(request, "Для поиска по открытым данным создайте обычную поездку.")
        return redirect("accommodations:housing", trip_id=trip_id)
    snapshot = services.criteria_snapshot(trip)
    if not trip.search_city:
        messages.warning(request, "Укажите город назначения, чтобы найти жильё.")
        return redirect("accommodations:housing", trip_id=trip_id)
    criteria = SearchCriteria(trip.search_city, trip.start_date, trip.end_date, trip.planned_guests)
    coordinates = services.online_coordinates(trip)
    source_result = OpenStreetMapHousing(coordinates).search(criteria)
    if not source_result.records and not source_result.references:
        references = housing_references(criteria.city, coordinates)
        source_result = SearchResult(
            diagnostics=(*source_result.diagnostics, Diagnostic(
                "GeoNames", "snapshot", f"Справочных гостиниц в локальной выгрузке: {len(references)}.",
            )), complete=source_result.complete, references=references,
        )
    try:
        run = services.run_search(
            request.user, trip_id, demo=False, source_result=source_result,
            expected_criteria=snapshot, expected_coordinates=coordinates,
        )
    except ValueError as error:
        messages.warning(request, str(error))
        return redirect("accommodations:housing", trip_id=trip_id)
    return redirect("accommodations:results", trip_id=trip_id, run_id=run.pk)


@never_cache
@login_required
@require_POST
def search_brave(request, trip_id):
    trip = trip_membership(request.user, trip_id, organizer=True).trip
    if trip.is_demo:
        return redirect("accommodations:housing", trip_id=trip_id)
    if not trip.search_city:
        messages.warning(request, "Укажите город назначения, чтобы найти жильё.")
        return redirect("accommodations:housing", trip_id=trip_id)
    criteria = SearchCriteria(trip.search_city, trip.start_date, trip.end_date, trip.planned_guests)
    try:
        links = discover_links(criteria)
    except ProviderUnavailable as error:
        messages.warning(request, str(error))
        return redirect("accommodations:housing", trip_id=trip_id)
    trip_membership(request.user, trip_id, organizer=True)
    return render(request, "accommodations/discovery.html", {"trip": trip, "links": links})


@never_cache
@login_required
@require_safe
def results(request, trip_id, run_id):
    membership = trip_membership(request.user, trip_id)
    run = get_object_or_404(SearchRun, pk=run_id, trip_id=trip_id)
    stale = run.criteria != services.criteria_snapshot(membership.trip)
    now = timezone.now()
    plans = []
    photos = listing_photos(membership.trip)
    for index, plan in enumerate(run.plans):
        snapshot = services.dated_snapshot(plan, now)
        snapshot["items"] = plan_cards(snapshot["items"], membership.trip, photos=photos, criteria=run.criteria)
        snapshot["walking_m"] = run.walking_distances.get(str(index))
        snapshot["walkable"] = not run.demo and bool(services.snapshot_walking_points(plan["items"]))
        plans.append((index, snapshot, [RECOMMENDATIONS[label] for label in plan["labels"]]))
    confirmed = [entry for entry in plans if entry[1]["verified_availability"] and not entry[1]["estimated_price"]]
    return render(request, "accommodations/results.html", {
        "trip": membership.trip, "run": run, "confirmed_plans": confirmed,
        "preliminary_plans": [entry for entry in plans if entry not in confirmed], "stale": stale,
        "pipeline_run": membership.trip.pipeline_runs.filter(housing_search=run).first(),
        "can_save": membership.role == TripRole.ORGANIZER and not stale,
    })


@login_required
@require_POST
def save(request, trip_id, run_id, index):
    services.save_plan(request.user, trip_id, run_id, index)
    messages.success(request, "План жилья сохранён.")
    return redirect("accommodations:housing", trip_id=trip_id)


@login_required
@require_POST
def calculate_walking(request, trip_id):
    trip = trip_membership(request.user, trip_id, organizer=True).trip
    plan = get_object_or_404(AccommodationPlan.objects.select_related("run"), trip=trip, demo=False)
    if plan.run.criteria != services.criteria_snapshot(trip):
        messages.warning(request, "Параметры изменились. Выполните новый подбор.")
    else:
        try:
            distance = walking_diameter(services.walking_points(plan))
        except RoutingUnavailable as error:
            messages.warning(request, str(error))
        else:
            if not services.store_walking_distance(request.user, trip_id, plan.pk, plan.saved_at, distance):
                messages.warning(request, "План изменился. Запустите расчёт ещё раз.")
    return redirect("accommodations:housing", trip_id=trip_id)


@login_required
@require_POST
def comparison_walking(request, trip_id, run_id, index):
    trip = trip_membership(request.user, trip_id, organizer=True).trip
    run = get_object_or_404(SearchRun, pk=run_id, trip=trip, demo=False)
    if run.criteria != services.criteria_snapshot(trip) or not 0 <= index < len(run.plans):
        raise Http404
    if str(index) not in run.walking_distances:
        try:
            distance = walking_diameter(services.snapshot_walking_points(run.plans[index]["items"]))
        except RoutingUnavailable as error:
            messages.warning(request, str(error))
        else:
            services.store_comparison_walking(request.user, trip_id, run_id, index, distance)
    return redirect("accommodations:results", trip_id=trip_id, run_id=run_id)


class CoordinatesView(LoginRequiredMixin, FormView):
    template_name = "accommodations/coordinates.html"
    form_class = CoordinatesForm

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            self.trip = trip_membership(request.user, kwargs["trip_id"], organizer=True).trip
            self.listing = get_object_or_404(SourceListing, trip=self.trip, pk=kwargs["listing_id"])
        return super().dispatch(request, *args, **kwargs)

    def get_initial(self):
        return {"latitude": self.listing.latitude, "longitude": self.listing.longitude}

    def get_context_data(self, **kwargs):
        return super().get_context_data(trip=self.trip, listing=self.listing, **kwargs)

    def post(self, request, *args, **kwargs):
        if request.POST.get("action") != "geocode":
            return super().post(request, *args, **kwargs)
        if not self.listing.address or self.listing.provenance == "demo":
            messages.error(request, "Для геокодирования нужен адрес реального предложения.")
            return redirect("accommodations:coordinates", trip_id=self.trip.pk, listing_id=self.listing.pk)
        try:
            suggestion = geocode(f"{self.listing.city}, {self.listing.address}", address_only=True)
        except RoutingUnavailable as error:
            messages.warning(request, str(error))
            return redirect("accommodations:coordinates", trip_id=self.trip.pk, listing_id=self.listing.pk)
        return self.render_to_response(self.get_context_data(
            form=CoordinatesForm(initial=suggestion), suggestion=suggestion["label"],
        ))

    def form_valid(self, form):
        services.save_coordinates(self.request.user, self.trip.pk, self.listing.pk, form.cleaned_data)
        messages.success(self.request, "Координаты сохранены. Выполните новый подбор.")
        return redirect("accommodations:housing", trip_id=self.trip.pk)
