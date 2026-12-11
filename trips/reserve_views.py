"""Organizer-only tools to supplement an existing draft without running it again."""

from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core import signing
from django.db import transaction
from django.db.models import OuterRef, Q, Subquery
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe
from django.views.generic import FormView

from providers.fallback import FallbackManager
from providers.heigit import RoutingUnavailable
from providers.overpass import known_opening_hours
from providers.prompts import MANUAL_TOPICS

from .models import PipelineRun
from .operator_service import ACTIVE, apply_response, draft_snapshot, fill_missing_hours, response_context
from .services import lock_trip_for, memberships_for, trip_membership

LABELS = {
    "housing": "Жильё", "price": "Тариф и вместимость", "coordinates": "Адреса и координаты",
    "activities": "Места и часы работы", "deals": "Действующие скидки",
}


class ReserveForm(forms.Form):
    source_notes = forms.CharField(label="JSON с проверенными сведениями", widget=forms.Textarea(attrs={"rows": 9}),
                                   max_length=16000)
    verified = forms.BooleanField(label="Я сверил сведения и фрагменты на страницах первоисточников")
    draft = forms.CharField(widget=forms.HiddenInput, max_length=4000)


@never_cache
@login_required
@require_safe
def operator_queue(request):
    if not request.user.is_staff:
        raise Http404
    latest = PipelineRun.objects.filter(trip_id=OuterRef("trip_id")).values("operator_pending")[:1]
    pending = memberships_for(request.user).annotate(
        needs_review=Subquery(latest),
    ).filter(needs_review=True).select_related("trip").order_by("trip__start_date")[:30]
    return render(request, "trips/operator_queue.html", {"pending": pending})


@method_decorator(never_cache, name="dispatch")
class ManualReserveView(LoginRequiredMixin, FormView):
    template_name = "trips/manual_reserve.html"
    form_class = ReserveForm

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not request.user.is_staff:
            raise Http404
        self.trip = trip_membership(request.user, kwargs["pk"]).trip
        if self.trip.is_demo or not self.trip.search_city:
            raise Http404
        return super().dispatch(request, *args, **kwargs)

    def get_initial(self):
        run = self.trip.pipeline_runs.first()
        return {"draft": signing.dumps(draft_snapshot(self.trip, run), salt="tripforge.reserve")}

    def get_context_data(self, **kwargs):
        topic = self.request.GET.get("topic", "housing")
        topic = topic if topic in MANUAL_TOPICS else "housing"
        return super().get_context_data(
            trip=self.trip, topics=LABELS.items(), active_label=LABELS[topic],
            prompt=response_context(self.trip, topic),
            google_url="https://www.google.com/search?" + urlencode({
                "udm": "50", "q": f"{self.trip.search_city} {MANUAL_TOPICS[topic]} {self.trip.start_date:%d.%m.%Y}",
            }), **kwargs,
        )

    @transaction.atomic
    def form_valid(self, form):
        trip = lock_trip_for(self.request.user, self.trip.pk).trip
        run = trip.pipeline_runs.first()
        try:
            submitted = signing.loads(form.cleaned_data["draft"], salt="tripforge.reserve", max_age=1800)
        except signing.BadSignature:
            submitted = None
        if submitted != draft_snapshot(trip, run) or (run and run.status in ACTIVE):
            form.add_error(None, "Параметры поездки изменились. Откройте резервную форму заново.")
            return self.form_invalid(form)
        try:
            rejected = apply_response(trip, run, form.cleaned_data["source_notes"])
        except ValueError as error:
            form.add_error("source_notes", str(error))
            return self.form_invalid(form)
        if rejected:
            messages.warning(self.request, " ".join(rejected[:4]))
        messages.success(self.request, "Черновик дополнен.")
        return redirect("trips:detail", pk=trip.pk)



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
                changed += fill_missing_hours(place, *hours[place.external_id])
    if changed:
        messages.success(request, f"Уточнено мест: {changed}.")
    else:
        messages.info(request, "Подтверждённые часы пока не найдены. Проверьте первоисточник.")
    return redirect("trips:detail", pk=pk)
