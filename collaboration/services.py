"""Shared state changes for HTML views, DRF and Telegram."""

from decimal import Decimal

from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from trips.models import MemberStatus, TripMember
from trips.services import lock_trip_for

from .calculations import net_balances, transfers
from .models import Expense, ExpenseShare, Notification, Poll, PollOption, Vote


def notify_trip(trip, text, *, actor=None):
    members = TripMember.objects.filter(trip=trip, status=MemberStatus.ACTIVE)
    if actor is not None:
        members = members.exclude(user=actor)
    Notification.objects.bulk_create(
        Notification(member_id=identifier, text=text)
        for identifier in members.values_list("pk", flat=True)
    )


def expense_summary(trip, expenses):
    balances = net_balances(
        (expense.payer_id, expense.amount, ((share.member_id, share.amount) for share in expense.shares.all()))
        for expense in expenses
    )
    names = {member.pk: member.user.get_username() for member in trip.memberships.select_related("user")}
    return (
        [(names[identifier], amount) for identifier, amount in sorted(balances.items())],
        [(names[debtor], names[creditor], amount) for debtor, creditor, amount in transfers(balances)],
    )


def replace_shares(expense, shares, *, preserved=()):
    members = TripMember.objects.filter(trip_id=expense.payer.trip_id)
    allowed = members.filter(status=MemberStatus.ACTIVE).values_list("pk", flat=True)
    eligible = set(allowed) | set(members.filter(pk__in=preserved).values_list("pk", flat=True))
    if not shares or not set(shares) <= eligible:
        raise ValueError("Укажите участников этой поездки.")
    if any(not value.is_finite() or value < 0 or value % Decimal("0.01") for value in shares.values()):
        raise ValueError("Доли должны быть неотрицательными суммами с точностью до копейки.")
    if sum(shares.values()) != expense.amount:
        raise ValueError("Сумма долей должна совпадать с расходом.")
    expense.shares.all().delete()
    ExpenseShare.objects.bulk_create(
        ExpenseShare(expense=expense, member_id=identifier, amount=amount)
        for identifier, amount in shares.items()
    )


@transaction.atomic
def record_expense(user, trip_id, values, shares, *, expense_id=None):
    payer = lock_trip_for(user, trip_id)
    existing = get_object_or_404(Expense, pk=expense_id, payer=payer) if expense_id is not None else None
    previously_assigned = tuple(existing.shares.values_list("member_id", flat=True)) if existing else ()
    expense = existing if existing is not None else Expense(payer=payer)
    for field in ("amount", "category", "occurred_on", "description"):
        setattr(expense, field, values[field])
    expense.full_clean()
    expense.save()
    replace_shares(expense, shares, preserved=previously_assigned)
    notify_trip(payer.trip, "Расходы поездки обновлены.", actor=user)
    return expense


def is_open(poll):
    return poll.closed_at is None and poll.ends_at > timezone.now()


@transaction.atomic
def cast_vote(user, trip_id, poll_id, option_id):
    membership = lock_trip_for(user, trip_id)
    poll = get_object_or_404(Poll, pk=poll_id, trip_id=trip_id)
    option = get_object_or_404(PollOption, pk=option_id, poll=poll)
    if not is_open(poll):
        raise ValueError("Голосование завершено.")
    vote, created = Vote.objects.get_or_create(
        poll=poll, member=membership, defaults={"option": option},
    )
    if not created:
        raise ValueError("Вы уже проголосовали.")
    return vote


@transaction.atomic
def end_poll(user, trip_id, poll_id):
    membership = lock_trip_for(user, trip_id, organizer=True)
    poll = get_object_or_404(Poll, trip=membership.trip, pk=poll_id)
    if not is_open(poll):
        raise ValueError("Голосование уже завершено.")
    poll.closed_at = timezone.now()
    poll.save(update_fields=["closed_at"])
    notify_trip(membership.trip, "Голосование завершено.", actor=user)
