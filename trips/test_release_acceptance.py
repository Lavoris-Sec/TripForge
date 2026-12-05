from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from decimal import Decimal
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import close_old_connections, connections
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from rest_framework.throttling import UserRateThrottle

from accommodations.services import dated_snapshot
from collaboration.calculations import budget_breakdown
from collaboration.models import Category
from itineraries.models import Place
from itineraries.planning import logistics
from itineraries.scheduling import propose_stops, transfer_minutes
from providers import evidence, tavily
from providers.contracts import SearchCriteria

from .models import Trip, TripMember, TripRole
from .pipeline import generate


@override_settings(SECURE_SSL_REDIRECT=False)
class ReleaseAcceptanceTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("release-owner")
        today = timezone.localdate()
        self.trip = Trip.objects.create(title="<b>Тестовая поездка</b>", origin="Минск", destination="Гродно",
                                        start_date=today, end_date=today + timedelta(days=2),
                                        planned_guests=6, budget_mode="total", budget=900, housing_budget=600,
                                        transport="car")
        TripMember.objects.create(trip=self.trip, user=self.owner, role=TripRole.ORGANIZER)
        self.client.force_login(self.owner)

    def test_budget_does_not_add_payments_to_the_same_planned_totals(self):
        view = budget_breakdown(Decimal(1000), 6, Category.choices, {"transport": Decimal(200)},
                                {"transport": Decimal(220), "food": Decimal(360), "housing": Decimal(400)},
                                {"transport": Decimal(95), "food": Decimal(380), "housing": Decimal(150)})
        self.assertEqual(view["actual"], Decimal(625))
        self.assertEqual(view["forecast"], Decimal(980))
        self.assertEqual(view["actual_left"], Decimal(375))
        self.assertEqual(view["forecast_left"], Decimal(20))
        self.assertEqual(view["forecast_per_guest"], Decimal("163.33"))
        self.assertFalse(next(row for row in view["categories"] if row["label"] == "Транспорт")["estimated"])

    def test_arrival_and_transfer_buffer_prevent_an_unrealistic_second_visit(self):
        day = SimpleNamespace(date=self.trip.start_date, start_time=time(10), end_time=time(18), budget=None)
        arrival = timezone.make_aware(datetime.combine(day.date, time(14)))
        events = logistics(self.trip, day, {}, SimpleNamespace(arrival=arrival), housing=True)
        first = Place(pk=1, name="А музей", latitude=53.68, longitude=23.82, open_from=time(13),
                      open_until=time(18), visit_minutes=60)
        far = Place(pk=2, name="Б музей", latitude=53.68, longitude=23.87, open_from=time(13),
                    open_until=time(17), visit_minutes=60)
        self.assertGreater(transfer_minutes(first, far), 30)
        proposed = propose_stops(day, [first, far], [], "", reserved=[event["blocked"] for event in events])
        self.assertEqual(proposed, [(first, time(14, 30), 60)])

    def test_quote_retains_historic_total_but_loses_availability_and_then_expires(self):
        stamp = timezone.now()
        plan = {"total": "444.06", "estimated_price": False, "verified_availability": True,
                "items": [{"source": "exa", "availability": "available", "fetched_at": stamp.isoformat(),
                           "availability_checked_at": stamp.isoformat()}]}
        eight = dated_snapshot(plan, stamp + timedelta(minutes=8))
        twenty = dated_snapshot(plan, stamp + timedelta(minutes=20))
        expired = dated_snapshot(plan, stamp + timedelta(minutes=31))
        self.assertTrue(eight["verified_availability"])
        self.assertTrue(twenty["estimated_price"])
        self.assertEqual(twenty["items"][0]["availability"], "unknown")
        self.assertFalse(twenty["quote_expired"])
        self.assertTrue(expired["quote_expired"])
        self.assertEqual(expired["total"], "444.06")

    def test_html_escapes_trip_title_and_protects_private_responses(self):
        response = self.client.get(reverse("trips:detail", args=[self.trip.pk]))
        self.assertContains(response, "&lt;b&gt;Тестовая поездка&lt;/b&gt;")
        self.assertNotContains(response, "<b>Тестовая поездка</b>")
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        self.assertIn("no-store", response.headers["Cache-Control"])

    def test_api_throttle_limits_an_authenticated_session(self):
        cache.clear()
        self.addCleanup(cache.clear)
        with patch.dict(UserRateThrottle.THROTTLE_RATES, {"user": "2/min"}):
            url = reverse("api:trips")
            self.assertEqual([self.client.get(url).status_code for _ in range(3)], [200, 200, 429])

    def test_model_claim_without_evidence_cannot_add_a_housing_offer(self):
        hit = tavily.SearchHit("https://example.com/offer/12345", "Квартира в Гродно",
                               "Описание студии. Источник не указал тариф.", timezone.now())
        _, listing, _, _ = evidence.verify_hit(
            SearchCriteria("Гродно", self.trip.start_date, self.trip.end_date, 6), hit, {"housing"},
            {"price": 25, "capacity": 6, "currency": "BYN", "price_unit": "night",
             "price_quote": "25 BYN за ночь", "capacity_quote": "до 6 гостей"},
        )
        self.assertIsNone(listing)

    @override_settings(TRIPFORGE_INTELLIGENCE_ENABLED=True, HEIGIT_API_KEY="", TAVILY_API_KEY="", GEMINI_API_KEY="",
                       EXA_API_KEY="", SERPER_API_KEY="", GEOAPIFY_API_KEY="", LOCATIONIQ_API_KEY="",
                       TRIPFORGE_OVERPASS_ENABLED=False, TRIPFORGE_PHOTON_ENABLED=False,
                       FIRECRAWL_API_KEY="", NOMINATIM_ENABLED=False)
    def test_pipeline_creates_a_partial_draft_without_provider_keys(self):
        run = generate(self.owner, self.trip.pk, mode="fast")
        self.assertEqual(run.status, "partial")
        self.assertEqual(self.trip.itinerary_days.count(), 3)
        self.assertIsNone(run.budget["housing"])
        self.assertFalse(self.trip.journey.route)


class SharedQuotaTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    @override_settings(TRIPFORGE_SEARCH_MONTHLY_LIMIT=1)
    def test_two_workers_cannot_spend_the_same_final_credit(self):
        gate = Barrier(2, timeout=5)

        def claim(trip):
            close_old_connections()
            try:
                gate.wait()
                tavily.reserve_credit(trip)
                return "reserved"
            except tavily.SearchUnavailable as error:
                return error.code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(claim, (101, 102)))
        self.assertCountEqual(results, ["reserved", "month_limit"])
