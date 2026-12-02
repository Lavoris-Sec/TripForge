from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe
from django.views.generic import FormView

from providers.contracts import SearchCriteria
from providers.heigit import RoutingUnavailable, geocode, walking_diameter
from providers.search import build_search_query
from trips.models import TripRole
from trips.services import trip_membership

from . import services
from .forms import CoordinatesForm, HousingSearchForm, ListingImportForm
from .models import AccommodationPlan, SearchRun, SourceListing

RECOMMENDATIONS = {"economy": "Экономный", "balanced": "Сбалансированный", "comfort": "Комфортный"}


@never_cache
@login_required
@require_safe
def housing(request, trip_id):
    membership = trip_membership(request.user, trip_id)
    trip = membership.trip
    plan = AccommodationPlan.objects.filter(trip=trip).select_related("run").first()
    criteria = SearchCriteria(trip.destination, trip.start_date, trip.end_date, trip.planned_guests)
    query, google_url = build_search_query(criteria)
    offers = Paginator(trip.source_listings.order_by("-fetched_at", "pk"), 25).get_page(request.GET.get("page"))
    stale = plan is not None and plan.run.criteria != services.criteria_snapshot(trip)
    return render(request, "accommodations/housing.html", {
        "trip": trip, "organizer": membership.role == TripRole.ORGANIZER,
        "offers": offers, "search_form": HousingSearchForm(), "query": query, "google_url": google_url,
        "plan": plan, "stale_plan": stale,
        "can_walk": plan is not None and not plan.demo and not stale and bool(services.walking_points(plan)),
        "last_run": trip.housing_searches.order_by("-pk").first(),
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


@login_required
@require_POST
def search(request, trip_id):
    trip_membership(request.user, trip_id, organizer=True)
    form = HousingSearchForm(request.POST)
    if form.is_valid():
        run = services.run_search(request.user, trip_id, demo=form.cleaned_data["demo"])
        return redirect("accommodations:results", trip_id=trip_id, run_id=run.pk)
    return redirect("accommodations:housing", trip_id=trip_id)


@never_cache
@login_required
@require_safe
def results(request, trip_id, run_id):
    membership = trip_membership(request.user, trip_id)
    run = get_object_or_404(SearchRun, pk=run_id, trip_id=trip_id)
    stale = run.criteria != services.criteria_snapshot(membership.trip)
    plans = [
        (index, plan, [RECOMMENDATIONS[label] for label in plan["labels"]])
        for index, plan in enumerate(run.plans)
    ]
    return render(request, "accommodations/results.html", {
        "trip": membership.trip, "run": run, "plans": plans, "stale": stale,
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
            suggestion = geocode(f"{self.listing.city}, {self.listing.address}")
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
