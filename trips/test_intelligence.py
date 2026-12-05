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
from providers.address import AddressResolver, _address_parts, _same_address
from providers.contracts import SearchCriteria
from providers.heigit import RoutingUnavailable
from providers.http import ProviderResponseError

from .models import PipelineRun, SearchCounter, Trip


@override_settings(
    SECURE_SSL_REDIRECT=False, TRIPFORGE_INTELLIGENCE_ENABLED=True, GEMINI_MODEL="gemini-3.1-flash-lite",
    GEMINI_API_KEY="test-gemini", TAVILY_API_KEY="test-tavily", TRIPFORGE_PHOTON_ENABLED=False,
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
        def find(_, endpoint, **kwargs):
            query = kwargs["payload"].get("query", "")
            if endpoint.endswith("/extract"):
                return {"results": [], "usage": {"credits": 0}}
            if "музеи" in query:
                return {"results": [{"url": museum, "title": "Художественный музей Минск",
                                     "content": "Минск. Художественный музей. Ежедневно 13:00-17:00."}]}
            return {"results": rows}

        search.side_effect = find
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
            {"longitude": 27.566, "latitude": 53.901, "label": "улица Ленина 10, Минск"},
            {"longitude": 27.568, "latitude": 53.901, "label": "улица Ленина 12, Минск"},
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
        self.assertEqual(stop.start_time.hour, 14)
        self.assertLessEqual(run.search_stats["reserved"], 10)
        self.assertEqual(run.search_stats["eligible"], 2)
        self.assertEqual(run.search_stats["located"], 2)
        self.assertLessEqual(SearchCounter.objects.get(pk=f"trip:{trip.pk}").used, run.search_stats["reserved"])
        self.assertEqual(SearchCounter.objects.get(pk=f"reported:trip:{trip.pk}").used, run.search_stats["reported"])

    @override_settings(TRIPFORGE_SEARCH_MONTHLY_LIMIT=2, TRIPFORGE_SEARCH_MAX_REQUESTS_PER_TRIP=1)
    @patch("providers.tavily.fetch_json", return_value={"results": []})
    def test_quotas_and_cache(self, fetch):
        for _ in range(3):
            self.client.post(reverse("trips:create"), self.trip_data)
        first, second, third = Trip.objects.order_by("pk")
        tavily.search(first.pk, "Минск жильё")
        cache.clear()
        tavily.search(first.pk, "Минск жильё")
        with self.assertRaises(tavily.SearchUnavailable):
            tavily.search(first.pk, "Минск музей")
        tavily.search(second.pk, "Минск музей")
        with self.assertRaises(tavily.SearchUnavailable):
            tavily.search(third.pk, "Минск кафе")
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
        result = discover(trip, SearchCriteria(trip.destination, trip.start_date, trip.end_date, 5),
                          mode=PipelineRun.Mode.FAST)
        (listing,) = result.housing.records
        self.assertEqual(listing.price, Decimal("50"))
        self.assertTrue(listing.price_from)
        self.assertEqual(listing.availability, "unknown")
        self.assertTrue(result.cards[0]["evidence"])
        self.assertIn("fallback", [item.code for item in result.housing.diagnostics])
        self.assertEqual(result.stats["search_requests"], 2)
        self.assertEqual(result.stats["extract_requests"], 0)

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

    @override_settings(TRIPFORGE_SEARCH_MONTHLY_LIMIT=2, TRIPFORGE_SEARCH_MAX_REQUESTS_PER_TRIP=3)
    @patch("providers.tavily.fetch_json")
    def test_extract_and_advanced_reserve_different_costs_and_only_keep_matching_urls(self, fetch):
        self.client.post(reverse("trips:create"), self.trip_data)
        trip = Trip.objects.get()
        source = "https://posutki.by/listing/1"
        example = tavily.SearchHit(source, "Квартира в Минске", "адрес", timezone.now())
        fetch.side_effect = [
            {"results": [{"url": source, "raw_content": "Стоимость 150 BYN за ночь. 5 гостей."},
                         {"url": "https://other.by/1", "raw_content": "100 BYN"}], "usage": {"credits": 0}},
            {"results": [], "usage": {"credits": 2}},
        ]
        usage = tavily.Usage()
        enriched, = tavily.extract(trip.pk, (example,), usage=usage)
        self.assertIn("150 BYN", enriched.text)
        tavily.search(trip.pk, "точные адреса", depth="advanced", usage=usage)
        with self.assertRaises(tavily.SearchUnavailable):
            tavily.search(trip.pk, "ещё один", usage=usage)
        self.assertEqual((usage.extract_requests, usage.search_requests, usage.reserved, usage.reported), (1, 1, 3, 2))
        self.assertEqual(SearchCounter.objects.get(key__startswith="month:").used, 2)

    @override_settings(TRIPFORGE_SEARCH_MONTHLY_LIMIT=3, TRIPFORGE_SEARCH_MAX_REQUESTS_PER_TRIP=1,
                       TRIPFORGE_SEARCH_CONTINUATION_CREDITS=1)
    @patch("providers.tavily.fetch_json", return_value={"results": [], "usage": {"credits": 1}})
    def test_explicit_continuation_can_use_monthly_trip_allowance(self, fetch):
        self.client.post(reverse("trips:create"), self.trip_data)
        trip = Trip.objects.get()
        tavily.search(trip.pk, "Первый поиск")
        with self.assertRaises(tavily.SearchUnavailable) as initial:
            tavily.search(trip.pk, "Продолжение")
        self.assertEqual(initial.exception.code, "trip_limit")
        usage = tavily.Usage(continuation=True)
        tavily.search(trip.pk, "Продолжение", usage=usage)
        with self.assertRaises(tavily.SearchUnavailable) as repeated:
            tavily.search(trip.pk, "Ещё одно продолжение", usage=usage)
        self.assertEqual(repeated.exception.code, "continuation_limit")
        self.assertEqual(SearchCounter.objects.get(key__startswith="month:").used, 2)
        self.assertEqual(fetch.call_count, 2)

    def test_separate_price_and_capacity_and_json_ld(self):
        start = timezone.localdate()
        criteria = SearchCriteria("Минск", start, start + timedelta(days=2), 5)
        raw = ('JSON-LD {"@type":"VacationRental","address":{"streetAddress":"улица Ленина 12",'
               '"addressLocality":"Минск"},"geo":{"latitude":53.9,"longitude":27.56}} JSON-LD-END')
        hit = tavily.SearchHit("https://minsk.sutochno.ru/1912345", "Квартира Минск",
                               "О квартире: максимум 6 гостей. " + "Удобства и условия. " * 20
                               + "2000 RUB за ночь. " + raw, timezone.now())
        card, listing, _, _ = evidence.verify_hit(criteria, hit, {"housing"}, {
            "price_quote": "2000 RUB за ночь.", "capacity_quote": "максимум 6 гостей.",
        }, rub_rate=Decimal("0.036"))
        self.assertEqual(listing.price, Decimal("72.00"))
        self.assertEqual(listing.capacity, 6)
        self.assertEqual((listing.latitude, listing.longitude), (Decimal("53.9"), Decimal("27.56")))
        self.assertEqual(card["coordinate_source"], "JSON-LD")
        self.assertEqual(card["classification"], "preliminary")

    def test_explicit_nightly_supplement_covers_third_guest(self):
        start = timezone.localdate()
        criteria = SearchCriteria("Брест", start, start + timedelta(days=2), 3)
        hit = tavily.SearchHit(
            "https://brest.sutochno.ru/2149338", "Квартира, Брест, Кирова улица, 118",
            "Брест. 3900 ₽ за сутки включает проживание не более 2 гостей. "
            "500 ₽ за сутки доплата за каждого дополнительного гостя свыше 2. Максимум гостей - 4.",
            timezone.now(),
        )
        card, listing, _, _ = evidence.verify_hit(criteria, hit, {"housing"}, {}, rub_rate=Decimal("0.036"))
        from accommodations.engine import stay_cost

        self.assertEqual((listing.price, listing.capacity), (Decimal("140.40"), 4))
        self.assertEqual((listing.max_guests, listing.included_guests, listing.extra_guest_price), (4, 2, Decimal("18.00")))
        self.assertEqual(stay_cost(listing, 2, 3), Decimal("316.80"))
        self.assertEqual(listing.address, "Кирова улица, 118")
        self.assertEqual(card["guest_supplement"], "500")
        self.assertFalse(card["verified_price"])

    def test_guest_review_counts_are_not_capacity(self):
        start = timezone.localdate()
        criteria = SearchCriteria("Брест", start, start + timedelta(days=2), 3)
        hit = tavily.SearchHit("https://brest.sutochno.ru/1589685", "Квартира, Брест",
                               "Брест. 3 709 гостей оставили отзывы. Цена 100 BYN за ночь.", timezone.now())
        card, listing, _, _ = evidence.verify_hit(criteria, hit, {"housing"}, {})
        self.assertIsNone(card["capacity"])
        self.assertIsNone(listing)

    @patch("providers.gemini.structured", return_value={"items": []})
    @patch("providers.tavily.search")
    def test_all_direct_results_are_partitioned_into_small_gemini_batches(self, search, structured):
        from .intelligence import discover

        search.return_value = tuple(
            tavily.SearchHit(f"https://realt.by/object/{10001 + i}", f"Квартира {i}, Минск",
                             "Минск. 100 BYN за ночь, до 5 гостей.", timezone.now())
            for i in range(5)
        )
        self.client.post(reverse("trips:create"), self.trip_data)
        trip = Trip.objects.get()
        result = discover(trip, SearchCriteria(trip.destination, trip.start_date, trip.end_date, 5),
                          mode=PipelineRun.Mode.FAST)
        sizes = [len(call.args[1]["results"]) for call in structured.call_args_list]
        self.assertEqual(sizes, [4, 1])
        self.assertEqual(result.stats["unique_listings"], 5)
        self.assertEqual(search.call_count, 2)

    @patch("providers.address.fetch_json")
    def test_photon_checks_city_street_and_exact_building(self, fetch):
        from providers.address import photon_address

        def feature(number, longitude):
            return {"properties": {"countrycode": "BY", "street": "вуліца Махновіча", "housenumber": number, "city": "Брэст"},
                    "geometry": {"type": "Point", "coordinates": [longitude, 52.09]}}

        fetch.return_value = {"features": [feature("116", 23.68), feature("118", 23.7)]}
        self.assertEqual(photon_address("улица Махновича 118", "Брест"), (52.09, 23.7))
        self.assertEqual(photon_address("улица Махновича 118", "Брест"), (52.09, 23.7))
        self.assertEqual(fetch.call_count, 1)

    @patch("providers.tavily.extract", return_value=())
    @patch("providers.gemini.structured", return_value={"items": []})
    @patch("providers.tavily.search")
    def test_balanced_mode_searches_near_anchor_and_keeps_real_multi_unit_plan(self, search, _, __):
        from .intelligence import discover, _queries

        def result(identifier, number, capacity, price):
            return tavily.SearchHit(
                f"https://realt.by/object/{identifier}", f"Квартира, улица Кирова {number}, Минск",
                f"Минск. Улица Кирова {number}. {price} BYN за ночь, до {capacity} гостей.", timezone.now(),
            )

        anchor = result(10011, 10, 5, 145)
        neighbors = (result(10012, 12, 3, 80), result(10015, 15, 2, 70))

        def lookup(_, query, **options):
            if '"улица Кирова"' in query:
                return neighbors
            return () if "музеи" in query else (anchor,)

        def coordinates(query, **options):
            number = int(query.split(",")[0].split()[-1])
            return {"latitude": 53.9000, "longitude": 27.5650 + (number - 10) / 10000,
                    "label": f"улица Кирова {number}, Минск, Беларусь"}

        search.side_effect = lookup
        self.client.post(reverse("trips:create"), self.trip_data)
        trip = Trip.objects.get()
        criteria = SearchCriteria(trip.destination, trip.start_date, trip.end_date, 5)
        fast = discover(trip, criteria, mode=PipelineRun.Mode.FAST, locator=AddressResolver(coordinates))
        self.assertEqual(fast.stats["combinations"], 1)
        self.assertEqual(fast.stats["neighborhood_queries"], 0)
        balanced = discover(trip, criteria, locator=AddressResolver(coordinates))
        self.assertGreaterEqual(balanced.stats["neighborhood_queries"], 1)
        self.assertEqual(balanced.stats["multi_object_combinations"], 1)
        self.assertEqual(balanced.stats["pairs_within_distance"], 1)
        trip.planned_guests = 9
        self.assertIn('"2 гостя"', _queries(trip)[2][1])
        self.assertIn('"5 гостей"', _queries(trip)[2][1])

    @patch("providers.gemini.sleep")
    @patch("providers.gemini.fetch_json")
    def test_gemini_switches_free_model_after_503_and_records_retry(self, fetch, delay):
        fetch.side_effect = [ProviderResponseError(status=503), {
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"items": []}'}]}}],
        }]
        budget = gemini.RequestBudget(2)
        answer = gemini.structured("Маршрут", {}, {"required": ["items"]}, budget=budget)
        self.assertEqual(answer, {"items": []})
        self.assertEqual(budget.used, 2)
        self.assertEqual(budget.failures[0]["kind"], "unavailable")
        self.assertEqual(budget.successful_models, {"gemini-3.5-flash-lite"})
        self.assertIn("gemini-3.5-flash-lite", fetch.call_args.args[1])
        delay.assert_called_once_with(1)

    @patch("providers.gemini.sleep")
    @patch("providers.gemini.fetch_json")
    def test_gemini_typed_failures_and_malformed_json_is_not_retried(self, fetch, delay):
        for error, kind in (
            (ProviderResponseError(status=429, retry_after=60), "rate_limit"),
            (ProviderResponseError(reason="network"), "network"),
            (ProviderResponseError(reason="timeout"), "timeout"),
        ):
            with self.subTest(kind=kind):
                cache.clear()
                fetch.reset_mock(side_effect=True)
                fetch.side_effect = error
                with self.assertRaises(gemini.GeminiUnavailable) as failure:
                    gemini.structured("Маршрут", {}, {})
                self.assertEqual(failure.exception.kind, kind)
                self.assertEqual(fetch.call_count, 2)
        cache.clear()
        fetch.reset_mock(side_effect=True)
        fetch.return_value = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "[]"}]}}]}
        with self.assertRaises(gemini.GeminiUnavailable) as malformed:
            gemini.structured("Маршрут", {}, {})
        self.assertEqual(malformed.exception.kind, "schema")
        self.assertEqual(fetch.call_count, 1)

    @patch("providers.gemini.fetch_json")
    def test_persistent_gemini_quota_stops_network_requests(self, fetch):
        SearchCounter.objects.create(key=f"gemini:day:{timezone.now():%Y%m%d}", used=60)
        with self.assertRaises(gemini.GeminiUnavailable) as failure:
            gemini.structured("Маршрут", {}, {})
        self.assertEqual(failure.exception.kind, "limit")
        fetch.assert_not_called()

    def test_address_matches_abbreviations_and_preserves_corpus(self):
        house, street = _address_parts("пр-т Дзержинского, 10 корп. 2", "Минск")
        self.assertEqual(house, "10к2")
        self.assertTrue(_same_address(house, street, "праспект Дзержинского 10, к. 2, Мінск", "Минск"))
        self.assertFalse(_same_address(house, street, "проспект Дзержинского 10, Минск", "Минск"))
        self.assertFalse(_same_address("10", street, "проспект Дзержинского 10, к. 2, Минск", "Минск"))

    @patch("providers.address._elements")
    @patch("providers.address.fetch_json")
    def test_photon_biases_city_and_uses_verified_belarusian_street_alias(self, fetch, elements):
        from providers.address import photon_address

        def feature(city, country, street, longitude):
            return {"properties": {"countrycode": country, "city": city, "street": street, "housenumber": "63"},
                    "geometry": {"type": "Point", "coordinates": [longitude, 53.694569]}}

        fetch.return_value = {"features": [
            feature("Усвяты", "RU", "улица Максима Горького", 23.8),
            feature("Гродна", "BY", "вуліца Максіма Горкага", 23.822847),
            {"properties": {"countrycode": "BY", "city": "Гродна", "osm_id": 123,
                            "osm_type": "W", "osm_key": "highway"}},
        ]}
        elements.return_value = ([{"type": "way", "id": 123, "tags": {
            "name:ru": "улица Максима Горького", "name:be": "вуліца Максіма Горкага",
        }}], timezone.now())
        self.assertEqual(photon_address("Горького Максима ул. 63", "Гродно"), (53.694569, 23.822847))
        params = fetch.call_args.kwargs["params"]
        self.assertEqual(params["q"], "Горького Максима ул. 63, Гродно")
        self.assertIn("lat", params)
        self.assertEqual(photon_address("ул. Максима Горького 63", "Гродно"), (53.694569, 23.822847))
        self.assertEqual(fetch.call_count, 1)
        elements.assert_called_once()

    def test_beds_alone_do_not_prove_rate_occupancy(self):
        start = timezone.localdate()
        criteria = SearchCriteria("Брест", start, start + timedelta(days=2), 5)
        hit = tavily.SearchHit("https://brest.sutochno.ru/321456", "Квартира, Брест",
                               "60 BYN за ночь. 5 спальных мест.", timezone.now())
        card, listing, _, _ = evidence.verify_hit(criteria, hit, {"housing"}, {})
        self.assertEqual(card["sleeping_places"], 5)
        self.assertIsNone(listing)

    @override_settings(TRIPFORGE_ADDRESS_OVERPASS_INSTANCE="dresel-europe")
    @patch("providers.address._elements")
    def test_batch_catalog_aliases_require_an_exact_or_unique_short_street(self, elements):
        from providers.address import _alias_key, _catalog_aliases

        elements.return_value = ([
            {"tags": {"name:ru": "улица Воинов-Освободителей", "name:be": "вуліца Воінаў-Вызваліцеляў"}},
            {"tags": {"name:ru": "улица Героев-Освободителей", "name:be": "вуліца Герояў-Вызваліцеляў"}},
            {"tags": {"name:ru": "улица Молодежная", "name:be": "вуліца Моладзевая"}},
        ], timezone.now())
        ambiguous = frozenset({"освободителей"})
        unique = frozenset({"молодежная"})
        _catalog_aliases("Брест", {ambiguous, unique})
        self.assertFalse(cache.get(_alias_key("Брест", ambiguous)))
        self.assertIn("вуліца Моладзевая", cache.get(_alias_key("Брест", unique)).values())
        elements.assert_called_once()

    def test_ads_at_same_exact_pin_need_evidence_of_distinct_units(self):
        from dataclasses import replace
        from accommodations.engine import distinct_web_units

        start = timezone.localdate()
        criteria = SearchCriteria("Брест", start, start + timedelta(days=2), 5)
        hit = tavily.SearchHit("https://brest.sutochno.ru/321456", "Квартира, Брест",
                               "Квартира в Бресте за 60 BYN за ночь, до 3 гостей.", timezone.now())
        _, listing, _, _ = evidence.verify_hit(criteria, hit, {"housing"}, {})
        first = replace(listing, latitude=Decimal("52.09"), longitude=Decimal("23.69"), address="ул. Ленина 10")
        second = replace(first, source_url="https://another.by/43156")
        self.assertFalse(distinct_web_units(first, second))
        self.assertTrue(distinct_web_units(replace(first, address="ул. Ленина 10 кв. 6"),
                                           replace(second, address="ул. Ленина 10 кв. 7")))

    def test_catalog_links_only_include_same_publisher_listing_pages(self):
        links = tavily._catalog_links(
            "https://brest.sutochno.ru/",
            "[Квартира на Кирова](/123456) [Тот же объект](/123456?utm_source=x)"
            " [Квартира, другой сайт](https://other.ru/999999) [Каталог квартир](/)",
        )
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0][:2], ("https://brest.sutochno.ru/123456", "Квартира на Кирова"))
