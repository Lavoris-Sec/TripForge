import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from providers import evidence, gemini, tavily
from providers.contracts import SearchCriteria
from providers.heigit import RoutingUnavailable

from .models import SearchCounter, Trip


@override_settings(
    SECURE_SSL_REDIRECT=False, TRIPFORGE_INTELLIGENCE_ENABLED=True, GEMINI_MODEL="gemini-3.1-flash-lite",
    GEMINI_API_KEY="test-gemini", TAVILY_API_KEY="test-tavily",
)
class IntelligenceTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = get_user_model().objects.create_user(username="organizer")
        self.client.force_login(self.user)
        start = timezone.localdate() + timedelta(days=14)
        end = start + timedelta(days=2)
        self.trip_data = {
            "title": "Из Гродно в Минск", "origin": "Гродно", "destination": "Минск",
            "start_date": start.isoformat(), "end_date": end.isoformat(), "planned_guests": 5,
            "budget_mode": "total", "budget": "1000", "housing_budget": "400", "transport": "car",
            "max_distance_m": 1000, "interests": "музеи",
        }

    @patch("providers.gemini.fetch_json")
    def test_description_prefills_only_supported_values_and_requires_confirmation(self, fetch):
        model = {
            "origin": "Гродно", "destination": "Минск", "planned_guests": "5", "budget": "5",
            "housing_budget": "9999", "start_date": self.trip_data["start_date"], "end_date": None,
        }
        fetch.return_value = {"candidates": [{
            "finishReason": "STOP", "content": {"parts": [{"text": json.dumps(model)}]},
        }]}
        response = self.client.post(reverse("trips:describe"), {
            "description": "Гродно → Минск, 5 гостей, выезд " + self.trip_data["start_date"],
        })
        self.assertEqual(response.status_code, 200)
        initial = response.context["form"].initial
        self.assertEqual(initial["planned_guests"], 5)
        self.assertEqual(initial["destination"], "Минск")
        self.assertNotIn("budget", initial)
        self.assertNotIn("housing_budget", initial)
        self.assertNotIn("end_date", initial)
        self.assertFalse(Trip.objects.exists())
        payload = fetch.call_args.kwargs["payload"]
        self.assertIn("systemInstruction", payload)
        self.assertIn("responseJsonSchema", payload["generationConfig"])
        self.assertNotIn("tools", payload)
        self.assertEqual(fetch.call_args.kwargs["retries"], 0)

    @patch("trips.pipeline.trip_discovery", side_effect=RoutingUnavailable("Недоступен"))
    @patch("trips.pipeline.directions")
    @patch("trips.pipeline.geocode")
    @patch("providers.gemini.structured")
    @patch("providers.tavily.fetch_json")
    def test_live_contract_feeds_engine_and_place_scheduler(self, search, extract, locate, route, _):
        first = "https://realt.by/listing/1"
        second = "https://nochy.by/listing/2"
        bogus = "https://invented.by/card"
        bad = "https://127.0.0.1/sneaky"
        museum = "https://museum.by/visit/1"
        rows = [
            {"url": first, "title": "Квартира Центральная, Минск",
             "content": "Минск. Квартира Центральная. 70 BYN за сутки, до 3 гостей. улица Ленина 10."},
            {"url": second, "title": "Квартира Парковая, Минск",
             "content": "Минск. Квартира Парковая. 90 BYN за сутки, до 2 гостей. улица Ленина 12."},
            {"url": bad, "title": "Квартира с непубличным URL", "content": "Минск. 1 BYN за сутки, до 9 гостей."},
        ]
        search.side_effect = [
            {"results": rows}, {"results": [{"url": museum, "title": "Художественный музей Минск",
                                            "content": "Минск. Художественный музей. Ежедневно 13:00-17:00."}]},
            {"results": rows},
        ]
        extract.return_value = {"items": [
            {"url": first, "title": "Квартира Центральная", "quote": "70 BYN за сутки, до 3 гостей.",
             "address": "улица Ленина 10", "capacity": 3, "price": 70},
            {"url": second, "title": "Квартира Парковая", "quote": "90 BYN за сутки, до 2 гостей.",
             "address": "улица Ленина 12", "capacity": 2, "price": 90},
            {"url": museum, "title": "Художественный музей", "hours": "13:00-17:00"},
            {"url": bogus, "title": "Квартира", "price": 1, "capacity": 100},
        ]}
        locate.side_effect = [
            {"longitude": 23.815269, "latitude": 53.698688}, {"longitude": 27.565, "latitude": 53.901},
            {"longitude": 27.566, "latitude": 53.901}, {"longitude": 27.568, "latitude": 53.901},
        ]
        route.return_value = {"meters": 278000, "seconds": 11200, "profile": "driving-car",
                              "points": [[23.815269, 53.698688], [27.565, 53.901]]}
        response = self.client.post(reverse("trips:create"), {**self.trip_data, "generate": "1"}, follow=True)
        trip = Trip.objects.get()
        run = trip.pipeline_runs.get()
        self.assertContains(response, first)
        self.assertNotContains(response, bogus)
        self.assertEqual(len(run.intelligence), 3)
        self.assertTrue(all(card["url"] != bad for card in run.intelligence))
        self.assertEqual(trip.housing_plan.total, Decimal("320"))
        self.assertEqual(trip.housing_plan.items.count(), 2)
        self.assertTrue(trip.housing_plan.estimated_price)
        self.assertFalse(trip.housing_plan.verified_availability)
        stop = trip.itinerary_days.first().stops.get(place__source_url=museum)
        self.assertEqual(stop.place.source_url, museum)
        self.assertEqual(stop.start_time.hour, 13)
        self.assertEqual(search.call_count, 3)
        self.assertTrue(all(call.kwargs["payload"]["search_depth"] == "basic" for call in search.call_args_list))
        self.assertEqual(SearchCounter.objects.get(pk=f"trip:{trip.pk}").used, 3)

    @override_settings(TRIPFORGE_SEARCH_MONTHLY_LIMIT=2, TRIPFORGE_SEARCH_MAX_REQUESTS_PER_TRIP=1)
    @patch("providers.tavily.fetch_json", return_value={"results": []})
    def test_quotas_and_cache(self, fetch):
        tavily.search(11, "Минск жильё")
        tavily.search(11, "Минск жильё")
        with self.assertRaises(tavily.SearchUnavailable):
            tavily.search(11, "Минск музей")
        tavily.search(12, "Минск музей")
        with self.assertRaises(tavily.SearchUnavailable):
            tavily.search(13, "Минск кафе")
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(SearchCounter.objects.get(key__startswith="month:").used, 2)

    @patch("providers.gemini.structured", side_effect=gemini.GeminiUnavailable("Недоступен"))
    @patch("providers.tavily.fetch_json")
    def test_deterministic_evidence_and_unconfirmed_price(self, fetch, _):
        from .intelligence import discover

        fetch.return_value = {"results": [{
            "url": "https://realt.by/listing/1", "title": "Квартира Центральная, Минск",
            "content": "Квартира Центральная в Минске: 50 BYN за сутки, до 5 гостей.",
        }]}
        self.client.post(reverse("trips:create"), self.trip_data)
        trip = Trip.objects.get()
        result = discover(trip, SearchCriteria(trip.destination, trip.start_date, trip.end_date, 5))
        (listing,) = result.housing.records
        self.assertEqual(listing.price, Decimal("50"))
        self.assertTrue(listing.price_from)
        self.assertEqual(listing.availability, "unknown")
        self.assertTrue(result.cards[0]["evidence"])
        self.assertEqual(result.housing.diagnostics[0].code, "fallback")

    def test_foreign_currency_and_catalog_prices_do_not_enter_engine(self):
        start = timezone.localdate()
        criteria = SearchCriteria("Минск", start, start + timedelta(days=2), 5)
        examples = (
            ("https://minsk.sutochno.ru/123", "Квартира Минск", "2400 ₽ за ночь, 6 гостей.", "RUB"),
            ("https://travel.kufar.by/l/minsk", "Квартиры Минск", "100 BYN за сутки, 5 гостей.", "BYN"),
        )
        for url, title, text, currency in examples:
            with self.subTest(url=url):
                hit = tavily.SearchHit(url, title, text, timezone.now())
                card, listing, _, _ = evidence.verify_hit(criteria, hit, {"housing"}, {})
                self.assertEqual(card["currency"], currency)
                self.assertIsNone(listing)

    def test_deal_requires_date_present_in_source_and_covering_trip(self):
        start = timezone.localdate()
        end = start + timedelta(days=2)
        validity = end + timedelta(days=1)
        criteria = SearchCriteria("Минск", start, end, 5)
        quote = f"Скидка до {validity:%d.%m.%Y}, цена 30 BYN."
        hit = tavily.SearchHit("https://www.slivki.by/deal/1", "Скидка в кафе, Минск", quote, timezone.now())
        _, _, _, deal = evidence.verify_hit(criteria, hit, {"activities"}, {
            "quote": quote, "valid_until": validity.isoformat(),
        })
        self.assertEqual(deal["valid_until"], validity)
        self.assertEqual(deal["price"], Decimal("30"))
        _, _, _, unverified = evidence.verify_hit(criteria, hit, {"activities"}, {
            "quote": quote, "valid_until": (validity + timedelta(days=1)).isoformat(),
        })
        self.assertIsNone(unverified)
