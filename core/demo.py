"""Seed a private, reproducible demonstration without contacting providers."""

from datetime import time, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from accommodations.services import run_search, save_plan, store_import
from collaboration.calculations import equal_shares
from collaboration.models import BudgetLine, Category, Poll, PollOption
from collaboration.services import record_expense
from itineraries.models import ItineraryDay, ItineraryStop, Journey, Place
from itineraries.scheduling import propose_stops
from providers.imports import import_listings
from trips.models import BudgetMode, Transport, Trip, TripMember, TripRole


@transaction.atomic
def seed_demo(user):
    owner = get_user_model().objects.select_for_update().get(pk=user.pk, is_active=True)
    existing = Trip.objects.filter(
        is_demo=True, memberships__user=owner, memberships__role=TripRole.ORGANIZER,
    ).first()
    if existing is not None:
        return existing, False

    start = timezone.localdate() + timedelta(days=14)
    trip = Trip.objects.create(
        title="Демо · Выходные в Минске", origin="Брест", destination="Минск",
        start_date=start, end_date=start + timedelta(days=2), planned_guests=5,
        budget_mode=BudgetMode.TOTAL, budget=Decimal("720.00"), housing_budget=Decimal("400.00"),
        transport=Transport.TRAIN, housing_types=["apartment"], max_distance_m=300,
        interests="музей, прогулка", is_demo=True,
    )
    membership = TripMember.objects.create(trip=trip, user=owner, role=TripRole.ORGANIZER)
    fixtures = settings.BASE_DIR / "providers" / "fixtures" / "housing_demo.csv"
    store_import(owner, trip.pk, import_listings(fixtures, demo=True))
    run = run_search(owner, trip.pk, demo=True)
    if run.plans:
        save_plan(owner, trip.pk, run.pk, 0)

    Journey.objects.create(
        trip=trip, origin_latitude=Decimal("52.097"), origin_longitude=Decimal("23.734"),
        destination_latitude=Decimal("53.900"), destination_longitude=Decimal("27.560"),
        notes="Демонстрационные точки. Время отправления и прибытия требует ручного ввода.",
    )
    Place.objects.bulk_create([
        Place(
            trip=trip, name="Демо · Прогулка у набережной", category="прогулка", source="demo",
            latitude=Decimal("53.903"), longitude=Decimal("27.557"), visit_minutes=45, cost=Decimal("0"),
        ),
        Place(
            trip=trip, name="Демо · Музей группы", category="музей", source="demo",
            latitude=Decimal("53.897"), longitude=Decimal("27.560"),
            open_from=time(10), open_until=time(17), visit_minutes=80, cost=Decimal("24"),
        ),
    ])
    day = ItineraryDay.objects.create(trip=trip, date=start, start_time=time(10), end_time=time(18), budget=Decimal("45"))
    ItineraryStop.objects.bulk_create(
        ItineraryStop(day=day, place=place, start_time=clock, minutes=minutes)
        for place, clock, minutes in propose_stops(day, trip.places.all(), [], trip.interests)
    )
    BudgetLine.objects.bulk_create(
        BudgetLine(trip=trip, category=category, amount=Decimal(amount))
        for category, amount in [(Category.HOUSING, "400"), (Category.FOOD, "120"), (Category.TRANSPORT, "150")]
    )
    amount = Decimal("10.51")
    record_expense(owner, trip.pk, {
        "amount": amount, "category": Category.FOOD, "occurred_on": start,
        "description": "Демо · Перекус в дороге",
    }, equal_shares(amount, [membership.pk]))
    poll = Poll.objects.create(trip=trip, question="Демо · Где проведём первую половину дня?", ends_at=timezone.now() + timedelta(days=7))
    PollOption.objects.bulk_create(PollOption(poll=poll, label=label) for label in ("В музее", "На набережной"))
    return trip, True
