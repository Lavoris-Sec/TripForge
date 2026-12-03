from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe
from django.views.generic import FormView, ListView, TemplateView
from django.views.generic.edit import DeleteView, UpdateView

from collaboration.services import notify_trip
from providers.gemini import GeminiUnavailable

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

    def form_valid(self, form):
        response = super().form_valid(form)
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
    return render(request, "trips/detail.html", {
        "trip": trip, "organizer": organizer,
        "pipeline_run": latest,
        "mode_form": HousingModeForm(initial={"search_mode": latest.search_mode if latest else PipelineRun.Mode.BALANCED}),
        "invitations": services.shareable_invitations(trip) if organizer else (),
        "memberships": trip.memberships.filter(status=MemberStatus.ACTIVE).select_related("user").order_by("role", "id"),
    })


@never_cache
@login_required
@require_safe
def pipeline_status(request, pk):
    trip = services.trip_membership(request.user, pk).trip
    return render(request, "trips/pipeline_status.html", {"trip": trip, "pipeline_run": trip.pipeline_runs.first()})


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
