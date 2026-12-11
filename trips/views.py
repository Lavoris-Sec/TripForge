from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.db.models import Prefetch
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe
from django.views.generic import FormView, ListView, TemplateView
from django.views.generic.edit import DeleteView, UpdateView

from accommodations.models import AccommodationPlan, SearchRun
from accommodations.presentation import plan_cards
from accommodations.services import criteria_snapshot, dated_snapshot, saved_snapshot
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
from .housing_links import housing_search_links, source_link
from .models import MemberStatus, PipelineRun, Preference, TripRole


class TripListView(LoginRequiredMixin, ListView):
    template_name = "trips/list.html"
    context_object_name = "memberships"

    def get_queryset(self):
        return services.memberships_for(self.request.user).select_related("trip").order_by("-trip__start_date", "-trip_id")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        today = timezone.localdate()
        memberships = list(context["memberships"])
        context["upcoming"] = sorted((item for item in memberships if item.trip.end_date >= today),
                                     key=lambda item: (item.trip.start_date, item.trip_id))
        context["past"] = [item for item in memberships if item.trip.end_date < today]
        return context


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
            pipeline.request_generation(self.request.user, trip.pk, mode=mode_form.cleaned_data["search_mode"])
        return redirect("trips:detail", pk=trip.pk)


@method_decorator(never_cache, name="dispatch")
class TripDescriptionView(LoginRequiredMixin, FormView):
    template_name = "trips/description.html"
    form_class = TripDescriptionForm

    def form_valid(self, form):
        try:
            initial = intelligence.describe(self.request.user, form.cleaned_data["description"], TripForm())
        except intelligence.DescriptionDeferred as deferred:
            return redirect("trips:describe_wait", request_id=deferred.request.pk)
        except GeminiUnavailable:
            form.add_error(None, "Разбор описания временно недоступен. Заполните обычную форму поездки.")
            return self.form_invalid(form)
        return render(self.request, "trips/form.html", {
            "form": TripForm(initial={"max_distance_m": None, **initial}), "from_description": True,
            "mode_form": HousingModeForm(),
        })


@never_cache
@login_required
@require_safe
def describe_wait(request, request_id):
    from aibridge.models import AIRequest

    ai_request = get_object_or_404(AIRequest, pk=request_id, requested_by=request.user, kind=AIRequest.Kind.DESCRIBE)
    answered = ai_request.status in (AIRequest.Status.ANSWERED, AIRequest.Status.DONE)
    if request.GET.get("format") == "json":
        return JsonResponse({"status": ai_request.status, "ready": answered,
                             "open": ai_request.status in AIRequest.OPEN})
    description = ai_request.context.get("description", "")
    if answered:
        AIRequest.objects.filter(pk=ai_request.pk, status=AIRequest.Status.ANSWERED).update(status=AIRequest.Status.DONE)
        try:
            initial = intelligence.description_fields(ai_request.answer, description, TripForm())
        except GeminiUnavailable:
            initial = None
        if initial is not None:
            return render(request, "trips/form.html", {
                "form": TripForm(initial={"max_distance_m": None, **initial}), "from_description": True,
                "mode_form": HousingModeForm(),
            })
    return render(request, "trips/describe_wait.html", {
        "ai_request": ai_request, "waiting": ai_request.status in AIRequest.OPEN,
        "retry_form": TripDescriptionForm(initial={"description": description}),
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
                         if self.object.endpoint(role) != (form.initial[role], form.initial[f"{role}_point"])]
        if changed_roles:
            updates = {f"{role}_{axis}": None for role in changed_roles for axis in ("latitude", "longitude")}
            journey = Journey.objects.filter(trip=self.object).first()
            if journey:
                sources = {key: value for key, value in journey.point_sources.items() if key not in changed_roles}
                Journey.objects.filter(pk=journey.pk).update(route={}, point_sources=sources, **updates)
        services.save_verified_points(self.object, form.verified_points)
        if form.has_changed():
            self.object.pipeline_runs.filter(status=PipelineRun.Status.QUEUED).update(
                status=PipelineRun.Status.FAILED, finished_at=timezone.now(), operator_pending=False,
            )
            self.object.pipeline_runs.exclude(refinement_status="").update(refinement_status="", refinement={})
            self.object.pipeline_runs.filter(operator_pending=True).update(operator_pending=False)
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
    refinement = latest.refinement if latest and latest.refinement_status == PipelineRun.RefinementStatus.COMPLETE else {}
    housing_sources, other_sources = [], []
    operator_sources = latest.refinement.get("operator_sources", []) if latest else []
    for item in [*refinement.get("sources", []), *operator_sources]:
        if link := source_link(item["url"], trip=trip):
            if link not in housing_sources:
                housing_sources.append(link)
        else:
            other_sources.append(item)
    if housing_run:
        preferred = refinement.get("housing_choice", -1) if latest and latest.housing_search_id == housing_run.pk else -1
        if preferred >= 0 and (preferred >= len(housing_run.plans)
                               or dated_snapshot(housing_run.plans[preferred], now)["quote_expired"]):
            preferred = -1
        ranked = sorted(enumerate(housing_run.plans), key=lambda pair: (pair[0] != preferred, not pair[1]["labels"]))
        alternatives = [dict(dated_snapshot(item, now), suggested=index == preferred) for index, item in ranked[:3]]
    houses, selected = {}, []
    housing_state = None
    if plan:
        housing_state = saved_snapshot(plan, now)
        selected = plan_cards(housing_state["items"], trip)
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
    has_current_housing = (housing_state and not housing_state["quote_expired"]) or any(
        not item["quote_expired"] for item in alternatives
    )
    response = render(request, "trips/detail.html", {
        "trip": trip, "organizer": organizer,
        "pipeline_run": latest, "refinement": refinement,
        "map_data": {"markers": [*markers, *list(houses.values())[:40], *place_markers], "line": route.get("points", [])},
        "route": route,
        "route_supported": profile is not None, "missing_points": missing_points,
        "origin_endpoint": trip.endpoint("origin"), "destination_endpoint": trip.endpoint("destination"),
        "housing_run": housing_run, "housing_plan": plan, "housing_cards": selected, "alternatives": alternatives,
        "housing_state": housing_state,
        "housing_sources": housing_sources, "other_sources": other_sources,
        "housing_links": housing_search_links(trip) if not trip.is_demo and trip.search_city and not has_current_housing else None,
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
    latest = trip.pipeline_runs.first()
    if request.GET.get("refinement") == "1":
        response = {"status": latest.refinement_status if latest else "",
                    "operator_pending": bool(latest and latest.operator_pending)}
        if latest and latest.status in pipeline.ACTIVE_RUNS:
            response["generation_pending"] = True
        return JsonResponse(response)
    show_diagnostics = request.user.is_staff and request.GET.get("progress") != "1"
    template = "trips/pipeline_diagnostics.html" if show_diagnostics else "trips/pipeline_status.html"
    return render(request, template, {"trip": trip, "pipeline_run": latest})


@login_required
@require_POST
def generate_trip(request, pk):
    services.trip_membership(request.user, pk, organizer=True)
    mode_form = HousingModeForm(request.POST)
    if not mode_form.is_valid():
        messages.error(request, "Выберите один из доступных режимов поиска.")
        return redirect("trips:detail", pk=pk)
    try:
        pipeline.request_generation(request.user, pk, mode=mode_form.cleaned_data["search_mode"],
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
