"""Telegram command operations share Django's membership and ledger rules."""

import re
from decimal import Decimal

from django.conf import settings
from django.db import close_old_connections, transaction
from django.utils import timezone

from accommodations.models import AccommodationPlan
from accommodations.services import criteria_snapshot
from collaboration.calculations import equal_shares
from collaboration.models import Category
from collaboration.services import cast_vote, is_open, record_expense
from trips.services import lock_trip_for, memberships_for, trip_membership

from .models import TelegramExpenseReceipt, TelegramLink

MONEY = re.compile(r"[0-9]{1,8}(?:[.,][0-9]{1,2})?")
NOT_LINKED = ("Этот чат ещё не связан с аккаунтом TripForge. На сайте откройте «Профиль», затем «Telegram», "
              "и нажмите «Привязать Telegram».")


def db_call(operation, *args):
    close_old_connections()
    try:
        return operation(*args)
    finally:
        close_old_connections()


def _linked_user(telegram_id):
    link = TelegramLink.objects.select_related("user").filter(telegram_id=telegram_id, user__is_active=True).first()
    if link is None:
        raise ValueError(NOT_LINKED)
    return link.user


def site_url(path=""):
    base = settings.TRIPFORGE_SITE_URL.rstrip("/")
    return f"{base}{path}" if base.startswith(("https://", "http://")) else ""


def greeting(telegram_id):
    """The name to greet a linked person by, or None when the chat is not linked."""
    link = TelegramLink.objects.select_related("user").filter(telegram_id=telegram_id, user__is_active=True).first()
    return link.user.get_username() if link else None


def trip_choices(telegram_id):
    user = _linked_user(telegram_id)
    return list(memberships_for(user).order_by("-trip__start_date", "-trip_id")
                .values_list("trip_id", "trip__title")[:20])


def trips(telegram_id):
    return "\n".join(f"{trip_id} · {title}" for trip_id, title in trip_choices(telegram_id)) or "У вас пока нет поездок."


def plan(telegram_id, trip_id):
    membership = trip_membership(_linked_user(telegram_id), trip_id)
    trip = membership.trip
    header = f"{trip.title}\n{trip.origin} → {trip.destination}\n{trip.start_date:%d.%m.%Y} — {trip.end_date:%d.%m.%Y}"
    housing = AccommodationPlan.objects.filter(trip=trip).select_related("run").first()
    lines = [header]
    if housing:
        label = "Демо. " if housing.demo else ""
        status = " · параметры изменились" if housing.run.criteria != criteria_snapshot(trip) else ""
        if housing.estimated_price:
            status += " · предварительная цена"
        lines.append(f"{label}Жильё: {housing.total} BYN{status}")
    for day in trip.itinerary_days.prefetch_related("stops__place")[:7]:
        stops = list(day.stops.all()[:5])
        labels = [f"{stop.start_time:%H:%M} {stop.place.name}" for stop in stops]
        lines.append(f"{day.date:%d.%m.%Y}: {', '.join(labels) or 'посещений пока нет'}")
    return "\n".join(lines)


def poll_cards(telegram_id, trip_id):
    """Open polls with options and the person's current choice, for inline buttons."""
    user = _linked_user(telegram_id)
    trip = trip_membership(user, trip_id).trip
    cards = []
    for poll in trip.polls.filter(closed_at__isnull=True, ends_at__gt=timezone.now()).prefetch_related("options")[:5]:
        if not is_open(poll):
            continue
        mine = poll.votes.filter(member__user=user).values_list("option_id", flat=True).first()
        cards.append({
            "id": poll.pk, "question": poll.question, "ends_at": timezone.localtime(poll.ends_at),
            "options": [(option.pk, option.label) for option in poll.options.all()], "mine": mine,
        })
    return trip.title, cards


def polls(telegram_id, trip_id):
    trip = trip_membership(_linked_user(telegram_id), trip_id).trip
    current = trip.polls.filter(closed_at__isnull=True, ends_at__gt=timezone.now()).prefetch_related("options")[:5]
    rows = []
    for poll in current:
        if is_open(poll):
            options = ", ".join(f"{option.pk}: {option.label}" for option in poll.options.all())
            rows.append(f"{poll.pk} · {poll.question}\n{options}")
    return "\n\n".join(rows) or "Открытых голосований нет."


def vote(telegram_id, trip_id, poll_id, option_id):
    user = _linked_user(telegram_id)
    cast_vote(user, trip_id, poll_id, option_id)
    return "Голос учтён."


@transaction.atomic
def expense(telegram_id, trip_id, amount_text, category, message_id=None):
    user = _linked_user(telegram_id)
    membership = lock_trip_for(user, trip_id)
    if not MONEY.fullmatch(amount_text) or category not in Category.values:
        raise ValueError("Укажите сумму в BYN и категорию: housing, transport, food, activities или other.")
    amount = Decimal(amount_text.replace(",", "."))
    if amount <= 0:
        raise ValueError("Сумма должна быть больше нуля.")
    if message_id:
        link = TelegramLink.objects.select_for_update().filter(user=user, telegram_id=telegram_id).first()
        if link is None:
            raise ValueError(NOT_LINKED)
        _, created = TelegramExpenseReceipt.objects.get_or_create(link=link, message_id=message_id)
        if not created:
            return "Этот расход уже обработан."
    participants = list(membership.trip.memberships.filter(status="active").values_list("pk", flat=True))
    values = {"amount": amount, "category": category, "occurred_on": timezone.localdate(), "description": ""}
    record_expense(user, trip_id, values, equal_shares(amount, participants))
    people = len(participants)
    share = "только на вас" if people == 1 else f"поровну на {people} участников"
    shown = f"{amount:.2f}".replace(".", ",")
    return (f"Записал {shown} BYN, «{Category(category).label}», в поездку «{membership.trip.title}». "
            f"Сумма делится {share}.")
