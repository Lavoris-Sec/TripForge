from datetime import time, timedelta
from decimal import Decimal
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accommodations.models import SourceListing
from accommodations.presentation import plan_cards
from itineraries.models import ItineraryDay, Place
from itineraries.planning import estimates, logistics
from itineraries.scheduling import propose_stops
from providers import evidence, tavily
from providers.contracts import SearchCriteria

from .models import Trip, TripMember, TripRole


@override_settings(SECURE_SSL_REDIRECT=False, TRIPFORGE_HOUSING_IMAGE_DOMAINS={"media.example.com"})
class TravelDraftTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("draft-owner")
        today = timezone.localdate()
        self.trip = Trip.objects.create(title="Брест", origin="Минск", destination="Брест", transport="car",
                                        start_date=today, end_date=today + timedelta(days=2), planned_guests=6,
                                        budget_mode="total", budget=900, housing_budget=600)
        TripMember.objects.create(trip=self.trip, user=self.user, role=TripRole.ORGANIZER)
        self.client.force_login(self.user)

    def test_expense_calculation_uses_route_until_explicit_distance_is_set(self):
        trip = self.trip
        route = {"meters": 275000}
        self.assertIsNone(estimates(trip, route)["fuel"])
        trip.fuel_consumption, trip.fuel_price = Decimal("8"), Decimal("2.50")
        trip.food_daily_rate, trip.car_count, trip.fuel_round_trip = Decimal("20"), 2, True
        self.assertEqual(estimates(trip, route), {
            "fuel": Decimal("220.00"), "fuel_km": Decimal(550), "food": Decimal(360), "food_days": 3,
        })
        trip.food_days, trip.fuel_distance_km = 2, Decimal(400)
        self.assertEqual(estimates(trip, {})["fuel"], Decimal("160.00"))
        self.assertEqual(estimates(trip, {})["food"], Decimal(240))

    def test_activities_avoid_road_meals_and_hotel_slots(self):
        day = ItineraryDay(trip=self.trip, date=self.trip.start_date, start_time=time(10), end_time=time(18))
        events = logistics(self.trip, day, {"seconds": 9000}, None, housing=True)
        place = Place(pk=10, name="Музей", open_from=time(13), open_until=time(17), visit_minutes=60)
        reserved = [event["blocked"] for event in events]
        self.assertIn((13 * 60, 14 * 60), reserved)
        self.assertEqual(propose_stops(day, [place], [], "", reserved=reserved), [(place, time(14, 30), 60)])
        self.trip.return_time = time(14)
        last_day = SimpleNamespace(date=self.trip.end_date, start_time=time(10), end_time=time(18))
        self.assertTrue(any(event["label"] == "Обратная дорога" for event in
                            logistics(self.trip, last_day, {}, None, housing=True)))

    def test_organizer_photo_requires_allowed_domain_permission_and_csrf(self):
        listing = SourceListing.objects.create(
            trip=self.trip, source="manual", title="Квартира — цены и отзывы", type="apartment",
            source_url="https://example.com/1234", city="Брест", city_key="брест", capacity=4,
            price=100, currency="BYN", price_unit="night", price_from=False, provenance="import",
            fetched_at=timezone.now(), availability="unknown",
        )
        url = reverse("accommodations:photo", args=[self.trip.pk, listing.pk])
        allowed = "https://media.example.com/rooms/one.jpg"
        data = {"photo_url": allowed, "photo_permission": "on"}
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        self.assertEqual(csrf.post(url, data).status_code, 403)
        self.assertContains(self.client.post(url, {"photo_url": allowed}), "Нужны разрешение")
        self.assertContains(self.client.post(url, {**data, "photo_url": "https://other.example.com/rooms/one.jpg"}),
                            "Нужны разрешение")
        self.assertEqual(self.client.post(url, data).status_code, 302)
        row = {"source_url": listing.source_url, "title": listing.title, "cost": "200.00"}
        card, = plan_cards([row], self.trip)
        self.assertEqual((card["photo_url"], card["display_title"]), (allowed, "Квартира"))
        with override_settings(TRIPFORGE_HOUSING_IMAGE_DOMAINS=set()):
            self.assertEqual(plan_cards([row], self.trip)[0]["photo_url"], "")
        other = get_user_model().objects.create_user("draft-member")
        TripMember.objects.create(trip=self.trip, user=other)
        self.client.force_login(other)
        self.assertEqual(self.client.post(url, data).status_code, 404)

    def test_future_discount_cannot_cover_earlier_trip(self):
        start, end = self.trip.start_date, self.trip.end_date
        hit = tavily.SearchHit("https://example.com/deals/3211", "Скидка в Бресте",
                               f"Акция действует с {end:%d.%m.%Y} по {end + timedelta(days=2):%d.%m.%Y}.",
                               timezone.now())
        _, _, _, deal = evidence.verify_hit(SearchCriteria("Брест", start, end, 2), hit, {"activities"}, {})
        self.assertIsNone(deal)
