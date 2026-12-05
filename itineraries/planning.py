"""Editable assumptions for logistics and estimated travel costs."""

from datetime import datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from math import ceil

from django.utils.timezone import localtime

from trips.models import Transport

HANDOVER_MINUTES = 30


def estimates(trip, route):
    distance = trip.fuel_distance_km
    if distance is None and route.get("meters") is not None:
        distance = Decimal(route["meters"]) / 1000 * (2 if trip.fuel_round_trip else 1)
    fuel = None
    if trip.transport == Transport.CAR and None not in (distance, trip.fuel_consumption, trip.fuel_price):
        fuel = (distance * trip.fuel_consumption * trip.fuel_price * trip.car_count / 100).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP,
        )
    days = trip.food_days or ((trip.end_date - trip.start_date).days + 1)
    food = trip.food_daily_rate * trip.planned_guests * days if trip.food_daily_rate is not None else None
    return {"fuel": fuel, "fuel_km": distance if fuel is not None else None, "food": food, "food_days": days}


def logistics(trip, day, route, journey, *, housing):
    """Return display events and their occupied intervals in local wall time."""
    events = []
    date = day.date
    seconds = route.get("seconds")
    duration = timedelta(seconds=seconds) if type(seconds) is int and seconds >= 0 else None
    def local(field):
        value = getattr(journey, field, None)
        return localtime(value).replace(tzinfo=None) if value else None

    def add(label, start, end=None):
        if start is None:
            return
        if isinstance(start, time):
            start = datetime.combine(date, start)
        if end is None:
            end = start + timedelta(minutes=HANDOVER_MINUTES)
        today = datetime.combine(date, time.min)
        tomorrow = today + timedelta(days=1)
        if start < tomorrow and end > today:
            events.append({"label": label, "start": max(start, today).time(),
                           "blocked": (max(0, int((start - today).total_seconds() // 60)),
                                       min(1440, ceil((end - today).total_seconds() / 60)))})

    departure = local("departure") or (
        datetime.combine(trip.start_date, trip.planned_departure) if trip.planned_departure else None
    )
    arrival = local("arrival") or (departure + duration if departure and duration is not None else None)
    if departure:
        if arrival and arrival > departure:
            add("Дорога к месту назначения", departure, arrival)
        elif departure.date() == date:
            events.append({"label": "Отправление · время прибытия требует уточнения", "start": departure.time(),
                           "blocked": (0, 0)})
    elif arrival:
        add("До прибытия в город", datetime.combine(trip.start_date, time.min), arrival)
    if arrival and arrival.date() == date:
        events.append({"label": "Прибытие", "start": arrival.time(), "blocked": (0, 0)})
    if date == trip.start_date and housing and trip.check_in_time:
        check_in = datetime.combine(date, trip.check_in_time)
        if arrival and arrival > check_in:
            check_in = arrival
        add("Заселение", check_in)
    elif date != trip.start_date and housing and arrival and arrival.date() == date and trip.check_in_time:
        add("Заселение", max(arrival, datetime.combine(date, trip.check_in_time)))
    if date == trip.end_date:
        if housing:
            add("Выселение", trip.check_out_time)
        if trip.return_time:
            start = datetime.combine(date, trip.return_time)
            add("Обратная дорога", start, datetime.combine(date + timedelta(days=1), time.min))
    lunch = (13 * 60, 14 * 60)
    if day.start_time <= time(13) and day.end_time >= time(14) and not any(
        event["blocked"][0] < lunch[1] and event["blocked"][1] > lunch[0] for event in events
    ):
        add("Перерыв на обед", time(13), datetime.combine(date, time(14)))
    return sorted(events, key=lambda event: event["start"])
