from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.db.models import Prefetch
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe
from django.views.generic import FormView, ListView, TemplateView
from django.views.generic.edit import DeleteView, UpdateView

from accommodations.models import AccommodationPlan, SearchRun
from accommodations.presentation import plan_cards
from accommodations.services import criteria_snapshot, dated_snapshot
from collaboration.models import Category
from collaboration.services import notify_trip
from itineraries import services as routing
from itineraries.models import ItineraryStop, Journey
from itineraries.planning import estimates, logistics
from providers.names import short_name
from providers.gemini import GeminiUnavailable
from providers import dadata

from . import intelligence, pipeline, services
from .forms import HousingModeForm, PreferenceForm, TripDescriptionForm, TripForm
from .models import MemberStatus, PipelineRun, Preference, TripRole


class TripListView(LoginRequiredMixin, ListView):
    template_name = "trips/list.html"
    context_object_name = "memberships"

    def get_queryset(self):
        return services.memberships_for(self.request.user).select_related("trip").order_by("-trip__start_date", "-trip_id")


class TripCreateView(LoginRequiredMixin, FormView):
    template_name = "trips/form.html"
    form_class = TripForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "user": self.request.user}

    def get_context_data(self, **kwargs):
        return super().get_context_data(mode_form=HousingModeForm(self.request.POST or None), **kwargs)

    def form_valid(self, form):
        mode_form = HousingModeForm(self.request.POST)
        if not mode_form.is_valid():
            return self.form_invalid(form)
        trip = services.create_trip(self.request.user, form)
        if self.request.POST.get("generate") == "1":
            pipeline.generate(self.request.user, trip.pk, mode=mode_form.cleaned_data["search_mode"])
        return redirect("trips:detail", pk=trip.pk)


@method_decorator(never_cache, name="dispatch")
class TripDescriptionView(LoginRequiredMixin, FormView):
    template_name = "trips/description.html"
    form_class = TripDescriptionForm

    def form_valid(self, form):
        try:
            initial = intelligence.describe(self.request.user, form.cleaned_data["description"], TripForm())
        except GeminiUnavailable as error:
            form.add_error(None, str(error))
            return self.form_invalid(form)
        return render(self.request, "trips/form.html", {
            "form": TripForm(initial={"max_distance_m": None, **initial}), "from_description": True,
            "mode_form": HousingModeForm(),
        })


class OrganizerTripMixin:
    def get_object(self, queryset=None):
        trip_id = self.kwargs["pk"]
        if self.request.method == "POST":
            return services.lock_trip_for(self.request.user, trip_id, organizer=True).trip
        return services.trip_membership(self.request.user, trip_id, organizer=True).trip

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)


class TripUpdateView(LoginRequiredMixin, OrganizerTripMixin, UpdateView):
    template_name = "trips/form.html"
    form_class = TripForm
    http_method_names = ["get", "post", "head", "options"]

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "user": self.request.user}

    def form_valid(self, form):
        response = super().form_valid(form)
        changed_roles = [role for role in ("origin", "destination")
                         if role in form.changed_data or f"{role}_point" in form.changed_data]
        if changed_roles:
            updates = {f"{role}_{axis}": None for role in changed_roles for axis in ("latitude", "longitude")}
            journey = Journey.objects.filter(trip=self.object).first()
            if journey:
                sources = {key: value for key, value in journey.point_sources.items() if key not in changed_roles}
                Journey.objects.filter(pk=journey.pk).update(route={}, point_sources=sources, **updates)
        services.save_verified_points(self.object, form.verified_points)
        if form.has_changed():
            notify_trip(self.object, "Параметры поездки изменены.", actor=self.request.user)
        return response

    def get_success_url(self):
        return reverse_lazy("trips:detail", kwargs={"pk": self.object.pk})


class TripDeleteView(LoginRequiredMixin, OrganizerTripMixin, DeleteView):
    template_name = "trips/delete.html"
    success_url = reverse_lazy("trips:list")
    http_method_names = ["get", "post", "head", "options"]


@never_cache
@login_required
@require_safe
def trip_detail(request, pk):
    membership = services.trip_membership(request.user, pk)
    trip = membership.trip
    organizer = membership.role == TripRole.ORGANIZER
    latest = trip.pipeline_runs.first()
    snapshot = criteria_snapshot(trip)
    journey = Journey.objects.filter(trip=trip).first()
    markers = routing.journey_markers(trip, journey)
    profile = routing.JOURNEY_PROFILES.get(trip.transport)
    route = routing.current_route(journey.route, routing.route_signature(profile, markers)) if journey else {}
    housing_run = SearchRun.objects.filter(trip=trip, demo=trip.is_demo).order_by("-created_at").first()
    if housing_run and housing_run.criteria != snapshot:
        housing_run = None
    plan = AccommodationPlan.objects.filter(trip=trip).select_related("run").prefetch_related("items").first()
    if plan and plan.run.criteria != snapshot:
        plan = None
    missing_points = [label for role in ("origin", "destination")
                      if (label := trip.endpoint(role)[1]) and (journey is None
                          or getattr(journey, f"{role}_latitude") is None
                          or getattr(journey, f"{role}_longitude") is None)]
    days = list(trip.itinerary_days.filter(date__range=(trip.start_date, trip.end_date)).prefetch_related(Prefetch(
        "stops", queryset=ItineraryStop.objects.select_related("place").order_by("start_time"),
    )))
    costs = [stop.place.cost for day in days for stop in day.stops.all() if stop.place.cost is not None]
    alternatives = []
    now = timezone.now()
    if housing_run:
        ranked = sorted(housing_run.plans, key=lambda item: not item["labels"])
        alternatives = [dated_snapshot(item, now) for item in ranked[:3]]
    houses, selected = {}, []
    if plan:
        saved = [{**item.snapshot, "cost": str(item.cost), "guests": item.guests} for item in plan.items.all()]
        selected = plan_cards(dated_snapshot({"items": saved, "estimated_price": plan.estimated_price,
                                              "verified_availability": plan.verified_availability}, now)["items"], trip)
    for item in [*selected, *(item for alternative in alternatives for item in alternative["items"])]:
        coordinates = routing.point(item.get("latitude"), item.get("longitude"))
        if coordinates:
            houses.setdefault(item["source_url"], {"name": item.get("address") or short_name(item["title"]),
                                                   "point": coordinates, "kind": "housing"})
    if latest and housing_run and latest.housing_search_id == housing_run.pk:
        for item in latest.intelligence[:100]:
            if item.get("kind") == "housing" and (coordinates := routing.point(item.get("latitude"), item.get("longitude"))):
                houses.setdefault(item["url"], {"name": item.get("address") or short_name(item["title"]),
                                               "point": coordinates, "kind": "housing"})
    places = list(trip.places.all()[:50])
    place_markers = [{"name": place.display_name, "point": coordinates, "kind": "place"}
                     for place in places if (coordinates := routing.point(place.latitude, place.longitude))]
    for day in days:
        events = logistics(trip, day, route, journey, housing=plan is not None)
        day.timeline = routing.timeline(day.stops.all(), events)
    manual = dict(trip.budget_lines.values_list("category", "amount"))
    budget = {
        "housing": plan.total if plan else None, "activities": sum(costs) if costs else None,
        "transport": manual.get(Category.TRANSPORT), "food": manual.get(Category.FOOD),
        **{f"estimate_{key}": value for key, value in estimates(trip, route).items()},
    }
    known = [budget[key] for key in ("housing", "activities", "transport", "food") if budget[key] is not None]
    budget["known_total"] = sum(known) if known else None
    response = render(request, "trips/detail.html", {
        "trip": trip, "organizer": organizer,
        "pipeline_run": latest,
        "map_data": {"markers": [*markers, *list(houses.values())[:40], *place_markers], "line": route.get("points", [])},
        "route": route,
        "route_supported": profile is not None, "missing_points": missing_points,
        "origin_endpoint": trip.endpoint("origin"), "destination_endpoint": trip.endpoint("destination"),
        "housing_run": housing_run, "housing_plan": plan, "housing_cards": selected, "alternatives": alternatives,
        "places": places[:6],
        "deals": list(routing.trip_deals(trip)[:6]),
        "days": days, "budget": budget,
        "mode_form": HousingModeForm(initial={"search_mode": latest.search_mode if latest else PipelineRun.Mode.BALANCED}),
        "invitations": services.shareable_invitations(trip) if organizer else (),
        "memberships": trip.memberships.filter(status=MemberStatus.ACTIVE).select_related("user").order_by("role", "id"),
    })
    response["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


@never_cache
@login_required
@require_safe
def pipeline_status(request, pk):
    trip = services.trip_membership(request.user, pk).trip
    template = "trips/pipeline_status.html" if request.GET.get("progress") == "1" else "trips/pipeline_diagnostics.html"
    return render(request, template, {"trip": trip, "pipeline_run": trip.pipeline_runs.first()})


@login_required
@require_POST
def generate_trip(request, pk):
    services.trip_membership(request.user, pk, organizer=True)
    mode_form = HousingModeForm(request.POST)
    if not mode_form.is_valid():
        messages.error(request, "Выберите один из доступных режимов поиска.")
        return redirect("trips:detail", pk=pk)
    try:
        pipeline.generate(request.user, pk, mode=mode_form.cleaned_data["search_mode"],
                          continuation=request.POST.get("continue_search") == "1")
    except ValueError as error:
        messages.warning(request, str(error))
    return redirect("trips:detail", pk=pk)


@never_cache
@login_required
@require_POST
def address_suggestions(request):
    if selection := request.POST.get("selection"):
        if len(selection) > 2048:
            return JsonResponse({"point": None}, status=400)
        return JsonResponse({"point": dadata.confirm(selection, request.user.pk)})
    query = " ".join(request.POST.get("q", "").split())
    city = " ".join(request.POST.get("city", "").split())
    if not 3 <= len(query) <= 180 or len(city) > 100 or any(char in query + city for char in "<>"):
        return JsonResponse({"items": []})
    return JsonResponse({"items": dadata.suggestions(query, city, request.user.pk)})


@login_required
@require_POST
def invite(request, pk):
    services.create_invitation(request.user, pk)
    messages.success(request, "Приглашение создано.")
    return redirect("trips:detail", pk=pk)


@login_required
@require_POST
def revoke_invite(request, pk, invitation_id):
    services.revoke_invitation(request.user, pk, invitation_id)
    return redirect("trips:detail", pk=pk)


@login_required
@require_POST
def revoke_member(request, pk, membership_id):
    services.revoke_membership(request.user, pk, membership_id)
    return redirect("trips:detail", pk=pk)


class InvitationView(LoginRequiredMixin, TemplateView):
    template_name = "trips/invitation.html"

    @method_decorator(never_cache)
    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        response["Referrer-Policy"] = "no-referrer"
        return response

    def get(self, request, *args, **kwargs):
        services.find_invitation(self.kwargs["token"])
        return self.render_to_response({})

    def post(self, request, *args, **kwargs):
        trip_id, joined = services.accept_invitation(request.user, self.kwargs["token"])
        if joined:
            messages.success(request, "Вы присоединились к поездке.")
        return redirect("trips:detail", pk=trip_id)


class PreferenceView(LoginRequiredMixin, FormView):
    template_name = "trips/preference.html"
    form_class = PreferenceForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        trip_id = self.kwargs["pk"]
        if self.request.method == "POST":
            self.membership = services.lock_trip_for(self.request.user, trip_id)
        else:
            self.membership = services.trip_membership(self.request.user, trip_id)
        preference = Preference.objects.filter(membership=self.membership).first()
        kwargs["instance"] = preference or Preference(membership=self.membership)
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["trip"] = self.membership.trip
        return context

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        form.save()
        messages.success(self.request, "Предпочтения сохранены.")
        return redirect("trips:detail", pk=self.membership.trip_id)
