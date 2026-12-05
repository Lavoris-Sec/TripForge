from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST, require_safe
from django.views.generic import FormView

from accommodations.models import AccommodationPlan
from accommodations.services import criteria_snapshot, saved_snapshot
from itineraries.models import ItineraryStop, Journey
from itineraries.planning import estimates
from itineraries.services import journey_route
from trips.models import MemberStatus, TripRole
from trips.services import lock_trip_for, trip_membership

from . import services
from .calculations import budget_breakdown
from .forms import BudgetForm, ExpenseForm, PollForm, VoteForm
from .models import BudgetLine, Category, Expense, Notification, Poll, PollOption, Vote


@login_required
@require_safe
def budget(request, trip_id):
    membership = trip_membership(request.user, trip_id)
    trip = membership.trip
    amounts = dict(trip.budget_lines.values_list("category", "amount"))
    actual = dict(
        Expense.objects.filter(payer__trip=trip).values("category").annotate(total=Sum("amount"))
        .values_list("category", "total")
    )
    housing = AccommodationPlan.objects.filter(trip=trip).select_related("run").first()
    if housing and housing.run.criteria != criteria_snapshot(trip):
        housing = None
    estimate = estimates(trip, journey_route(trip, Journey.objects.filter(trip=trip).first()))
    activities = ItineraryStop.objects.filter(day__trip=trip, day__date__range=(trip.start_date, trip.end_date))
    visit_total = activities.aggregate(total=Sum("place__cost"))["total"]
    breakdown = budget_breakdown(trip.total_budget, trip.planned_guests, Category.choices, amounts, {
        Category.HOUSING: housing.total if housing else None, Category.ACTIVITIES: visit_total,
        Category.TRANSPORT: estimate["fuel"], Category.FOOD: estimate["food"],
    }, actual)
    return render(request, "collaboration/budget.html", {
        "trip": trip, "organizer": membership.role == TripRole.ORGANIZER,
        **breakdown,
        "housing": housing,
        "housing_state": saved_snapshot(housing, timezone.now()) if housing else None,
        **{f"estimate_{key}": value for key, value in estimate.items()},
    })


class MemberFormView(LoginRequiredMixin, FormView):
    template_name = "collaboration/form.html"
    organizer = False
    title = ""

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            self.membership = trip_membership(request.user, kwargs["trip_id"], organizer=self.organizer)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        return super().get_context_data(title=self.title, trip=self.membership.trip, **kwargs)


class BudgetEditView(MemberFormView):
    organizer = True
    title = "Распределить бюджет"
    form_class = BudgetForm

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        self.membership = lock_trip_for(request.user, self.membership.trip_id, organizer=True)
        return super().post(request, *args, **kwargs)

    def get_form_kwargs(self):
        return dict(super().get_form_kwargs(), trip=self.membership.trip)

    def form_valid(self, form):
        trip = self.membership.trip
        for category, amount in form.cleaned_data.items():
            if amount is None:
                trip.budget_lines.filter(category=category).delete()
            else:
                BudgetLine.objects.update_or_create(trip=trip, category=category, defaults={"amount": amount})
        services.notify_trip(trip, "Плановый бюджет поездки обновлён.", actor=self.request.user)
        return redirect("collaboration:budget", trip_id=trip.pk)


@login_required
@require_safe
def expenses(request, trip_id):
    membership = trip_membership(request.user, trip_id)
    queryset = Expense.objects.filter(payer__trip_id=trip_id).select_related("payer__user").prefetch_related("shares__member__user")
    expense_page = Paginator(queryset, 30).get_page(request.GET.get("page"))
    return render(request, "collaboration/expenses.html", {
        "trip": membership.trip, "membership": membership, "expense_page": expense_page,
    })


@login_required
@require_safe
def settlement(request, trip_id):
    membership = trip_membership(request.user, trip_id)
    paid = Expense.objects.filter(payer__trip_id=trip_id).prefetch_related("shares")
    balances, transfers = services.expense_summary(membership.trip, paid)
    return render(request, "collaboration/settlement.html", {
        "trip": membership.trip, "balances": balances, "transfers": transfers,
    })


class ExpenseEditView(MemberFormView):
    title = "Расход"
    form_class = ExpenseForm

    def get_form_kwargs(self):
        existing_id = self.kwargs.get("expense_id")
        expense = get_object_or_404(Expense, payer=self.membership, pk=existing_id) if existing_id else None
        return dict(super().get_form_kwargs(), trip=self.membership.trip, instance=expense)

    def form_valid(self, form):
        try:
            services.record_expense(
                self.request.user, self.membership.trip_id, form.cleaned_data, form.cleaned_data["shares"],
                expense_id=self.kwargs.get("expense_id"),
            )
        except ValidationError as error:
            form.add_error(None, " ".join(error.messages))
            return self.form_invalid(form)
        except ValueError as error:
            form.add_error(None, str(error))
            return self.form_invalid(form)
        return redirect("collaboration:expenses", trip_id=self.membership.trip_id)


@login_required
@require_POST
@transaction.atomic
def remove_expense(request, trip_id, expense_id):
    membership = lock_trip_for(request.user, trip_id)
    expense = get_object_or_404(Expense, payer=membership, pk=expense_id)
    expense.delete()
    services.notify_trip(membership.trip, "Расходы поездки обновлены.", actor=request.user)
    return redirect("collaboration:expenses", trip_id=trip_id)


@login_required
@require_safe
def polls(request, trip_id):
    membership = trip_membership(request.user, trip_id)
    page = Paginator(membership.trip.polls.all(), 20).get_page(request.GET.get("page"))
    return render(request, "collaboration/polls.html", {
        "trip": membership.trip, "organizer": membership.role == TripRole.ORGANIZER, "polls": page,
    })


class PollCreateView(MemberFormView):
    organizer = True
    title = "Новое голосование"
    form_class = PollForm

    @transaction.atomic
    def form_valid(self, form):
        membership = lock_trip_for(self.request.user, self.membership.trip_id, organizer=True)
        poll = form.save(commit=False)
        if poll.ends_at <= timezone.now():
            form.add_error("ends_at", "Выберите срок в будущем.")
            return self.form_invalid(form)
        poll.trip = membership.trip
        poll.save()
        PollOption.objects.bulk_create(PollOption(poll=poll, label=label) for label in form.cleaned_data["options"])
        services.notify_trip(membership.trip, "Открыто новое голосование.", actor=self.request.user)
        return redirect("collaboration:poll", trip_id=membership.trip_id, poll_id=poll.pk)


@login_required
@require_safe
def poll_detail(request, trip_id, poll_id):
    membership = trip_membership(request.user, trip_id)
    poll = get_object_or_404(Poll, trip=membership.trip, pk=poll_id)
    return render(request, "collaboration/poll.html", {
        "trip": membership.trip, "poll": poll, "options": poll.options.annotate(vote_count=Count("votes")),
        "open": services.is_open(poll), "organizer": membership.role == TripRole.ORGANIZER,
        "voted": Vote.objects.filter(poll=poll, member=membership).exists(),
        "form": VoteForm(poll=poll),
    })


@login_required
@require_POST
def vote(request, trip_id, poll_id):
    membership = trip_membership(request.user, trip_id)
    poll = get_object_or_404(Poll, trip=membership.trip, pk=poll_id)
    form = VoteForm(request.POST, poll=poll)
    if form.is_valid():
        try:
            services.cast_vote(request.user, trip_id, poll_id, form.cleaned_data["option"].pk)
        except ValueError as error:
            messages.error(request, str(error))
    else:
        messages.error(request, "Укажите вариант этого голосования.")
    return redirect("collaboration:poll", trip_id=trip_id, poll_id=poll_id)


@login_required
@require_POST
def close_poll(request, trip_id, poll_id):
    try:
        services.end_poll(request.user, trip_id, poll_id)
    except ValueError as error:
        messages.error(request, str(error))
    return redirect("collaboration:poll", trip_id=trip_id, poll_id=poll_id)


def _notifications(user):
    return Notification.objects.filter(member__user=user, member__status=MemberStatus.ACTIVE)


@login_required
@require_safe
def notifications(request):
    entries = _notifications(request.user).select_related("member__trip")
    page = Paginator(entries, 25).get_page(request.GET.get("page"))
    return render(request, "collaboration/notifications.html", {"entries": page})


@login_required
@require_POST
def read_notification(request, notification_id):
    entry = get_object_or_404(_notifications(request.user), pk=notification_id)
    _notifications(request.user).filter(pk=entry.pk, read_at__isnull=True).update(read_at=timezone.now())
    return redirect("collaboration_notifications:list")
