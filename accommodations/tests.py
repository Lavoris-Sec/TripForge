from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest import TestCase as UnitTest
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from providers.contracts import Availability, Diagnostic, HousingReference, Provenance, SearchCriteria, SearchResult
from providers.heigit import RoutingUnavailable, geocode, walking_diameter
from providers.imports import import_listings
from trips.models import BudgetMode, Transport, Trip, TripMember, TripRole

from .engine import select_plans
from .housing_index import merge_offers, reuse_facts
from .models import AccommodationPlan, HousingIndexEntry, SearchRun, SourceListing
from .services import run_search

DEMO = Path(__file__).resolve().parents[1] / "providers" / "fixtures" / "housing_demo.csv"


class EngineTests(UnitTest):
    def setUp(self):
        self.first, self.second = import_listings(DEMO, demo=True).records
        self.criteria = SearchCriteria("Минск", date(2027, 1, 2), date(2027, 1, 4), 5)

    def test_selects_two_plus_three_and_exact_price_for_two_nights(self):
        priced = replace(self.second, fees=Decimal("10.03"))
        result = select_plans([self.first, priced], self.criteria, budget=Decimal("382"), radius_m=300)
        plan, = result.plans
        self.assertEqual(plan.assigned, (2, 3))
        self.assertEqual(plan.total, Decimal("381.03"))
        self.assertLess(plan.diameter_m, 300)
        self.assertFalse(plan.estimated_price)
        self.assertFalse(plan.verified_availability)
        self.assertFalse(result.limited)

    def test_excludes_distant_expensive_unavailable_and_duplicate_listings(self):
        unavailable = replace(
            self.second, availability=Availability.UNAVAILABLE,
            availability_from=date(2027, 1, 3), availability_to=date(2027, 1, 4),
            availability_checked_at=timezone.now(),
        )
        for invalid in (
            replace(self.second, latitude=Decimal("54")),
            replace(self.second, price=Decimal("300")),
            replace(self.second, source_url=self.first.source_url),
            replace(self.second, capacity=None),
            replace(self.second, latitude=None, longitude=None),
            unavailable,
        ):
            with self.subTest(item=invalid):
                result = select_plans([self.first, invalid], self.criteria, budget=Decimal("400"), radius_m=300)
                self.assertEqual(result.plans, ())

    def test_every_pair_must_fit_radius(self):
        center = replace(self.first, capacity=2, latitude=Decimal("53.9"), longitude=Decimal("27.56"))
        east = replace(self.second, capacity=2, latitude=center.latitude, longitude=Decimal("27.562"))
        west = replace(
            east, source_url="https://example.com/3", external_id="3", longitude=Decimal("27.558"),
        )
        result = select_plans([center, east, west], self.criteria, budget=Decimal("700"), radius_m=200)
        self.assertEqual(result.plans, ())

    def test_time_and_candidate_limits_are_visible(self):
        small = select_plans(
            [self.first, self.second], self.criteria, budget=Decimal("400"), radius_m=300, max_candidates=1,
        )
        self.assertTrue(small.limited)
        with patch("accommodations.engine.monotonic", side_effect=[0, 2]):
            timeout = select_plans([self.first], self.criteria, budget=Decimal("400"), radius_m=300)
        self.assertTrue(timeout.timed_out)
        self.assertEqual(timeout.plans, ())

    def test_ranking_produces_distinct_economy_and_comfort(self):
        single = replace(
            self.first, source_url="https://example.com/whole-house", external_id="whole-house",
            capacity=6, price=Decimal("235"), latitude=None, longitude=None,
        )
        result = select_plans(
            [single, self.second, self.first], self.criteria, budget=Decimal("600"), radius_m=300,
        )
        ranked = dict(result.recommendations)
        self.assertEqual(ranked["economy"].assigned, (2, 3))
        self.assertEqual(ranked["comfort"].assigned, (5,))

    def test_surcharges_allow_comparing_economy_with_equal_occupancy(self):
        first = replace(self.first, capacity=5, price=Decimal(80))
        second = replace(self.second, capacity=3, included_guests=1,
                         price=Decimal(90), extra_guest_price=Decimal(12))
        result = select_plans([first, second], replace(self.criteria, guests=6), budget=Decimal(400), radius_m=300)
        ranked = dict(result.recommendations)
        self.assertEqual((ranked["economy"].assigned, ranked["economy"].total), ((5, 1), Decimal(340)))
        self.assertEqual((ranked["comfort"].assigned, ranked["comfort"].total), ((3, 3), Decimal(388)))


class GeocodingTests(UnitTest):
    @override_settings(HEIGIT_API_KEY="test-value")
    def test_address_lookup_rejects_a_city_centre(self):
        payload = {"features": [{
            "geometry": {"type": "Point", "coordinates": [27.562, 53.902]},
            "properties": {"country_a": "BLR", "layer": "locality", "label": "Минск"},
        }]}
        with patch("providers.heigit._request_data", return_value=payload) as fetch:
            with self.assertRaisesRegex(RoutingUnavailable, "точный адрес"):
                geocode("Минск, проспект Независимости 116", address_only=True)
        self.assertEqual(fetch.call_args.kwargs["query"]["layers"], "address")

    @override_settings(HEIGIT_API_KEY="")
    def test_missing_key_fails_before_network(self):
        with patch("providers.heigit.fetch_json") as fetch:
            with self.assertRaises(RoutingUnavailable):
                geocode("Минск")
        fetch.assert_not_called()

    @override_settings(HEIGIT_API_KEY="test-value")
    def test_geocoding_caches_validated_coordinates(self):
        cache.clear()
        self.addCleanup(cache.clear)
        document = {"features": [{
            "geometry": {"type": "Point", "coordinates": [27.562, 53.902]},
            "properties": {"country_a": "BLR", "label": "Минск"},
        }]}
        with patch("providers.heigit._request_data", return_value=document) as fetch:
            self.assertEqual(geocode("  Минск ")["latitude"], 53.902)
            self.assertEqual(geocode("минск")["longitude"], 27.562)
        fetch.assert_called_once_with(
            "/pelias/v1/search", query={"text": "Минск", "boundary.country": "BY", "size": 1},
        )

    def test_walking_diameter_checks_both_directions(self):
        points = [(27.56, 53.9), (27.562, 53.902)]
        with patch("providers.heigit._request_data", return_value={"distances": [[0, 318], [345.3, 0]]}):
            self.assertEqual(walking_diameter(points), 346)
        with patch("providers.heigit._request_data", return_value={"distances": [[0, None], [345, 0]]}):
            with self.assertRaises(RoutingUnavailable):
                walking_diameter(points)


@override_settings(SECURE_SSL_REDIRECT=False)
class HousingFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.organizer = users.create_user(username="organizer")
        cls.member = users.create_user(username="member")
        cls.outside = users.create_user(username="outside")
        cls.trip = Trip.objects.create(
            title="Поездка", origin="Брест", destination="Минск",
            start_date=date(2027, 1, 2), end_date=date(2027, 1, 4), planned_guests=5,
            budget_mode=BudgetMode.TOTAL, budget=Decimal("600"), housing_budget=Decimal("400"),
            transport=Transport.TRAIN, max_distance_m=300,
        )
        TripMember.objects.create(trip=cls.trip, user=cls.organizer, role=TripRole.ORGANIZER)
        TripMember.objects.create(trip=cls.trip, user=cls.member)

    def url(self, action, *args):
        return reverse(f"accommodations:{action}", args=[self.trip.pk, *args])

    def upload_demo(self):
        upload = SimpleUploadedFile("housing_demo.csv", DEMO.read_bytes(), content_type="text/csv")
        return self.client.post(self.url("import"), {"file": upload})

    def test_import_compute_and_preserve_snapshot(self):
        self.client.force_login(self.organizer)
        self.assertRedirects(self.upload_demo(), self.url("housing"))
        self.assertRedirects(self.upload_demo(), self.url("housing"))
        self.assertEqual(SourceListing.objects.count(), 2)

        self.client.post(self.url("search"))
        self.assertEqual(SearchRun.objects.get().plans, [])
        response = self.client.post(self.url("search"), {"demo": "on"})
        run = SearchRun.objects.get(demo=True)
        self.assertRedirects(response, self.url("results", run.pk))
        self.assertContains(self.client.get(self.url("results", run.pk)), "Демонстрационные данные")
        self.assertRedirects(self.client.post(self.url("save", run.pk, 0)), self.url("housing"))

        SourceListing.objects.filter(price=Decimal("105")).update(price=Decimal("500"))
        plan = AccommodationPlan.objects.get()
        self.assertEqual(plan.total, Decimal("371.00"))
        self.assertEqual(sum(plan.items.values_list("guests", flat=True)), 5)
        self.assertIn("105.00", {item.snapshot["price"] for item in plan.items.all()})

        self.client.force_login(self.member)
        self.assertContains(self.client.get(self.url("housing")), "Сохранённый план")
        self.assertEqual(self.client.post(self.url("save", run.pk, 0)).status_code, 404)
        self.assertEqual(self.client.post(self.url("search"), {"demo": "on"}).status_code, 404)
        self.assertEqual(self.upload_demo().status_code, 404)
        self.client.force_login(self.outside)
        self.assertEqual(self.client.get(self.url("results", run.pk)).status_code, 404)
        self.assertEqual(self.client.get(self.url("housing")).status_code, 404)

    def test_changed_criteria_cannot_save_historical_plan(self):
        self.client.force_login(self.organizer)
        self.upload_demo()
        self.client.post(self.url("search"), {"demo": "on"})
        run = SearchRun.objects.get()
        Trip.objects.filter(pk=self.trip.pk).update(planned_guests=6)
        self.assertEqual(self.client.post(self.url("save", run.pk, 0)).status_code, 404)
        self.assertFalse(AccommodationPlan.objects.exists())

    def test_continuation_keeps_fresh_offer_but_not_its_expired_availability_or_fees(self):
        now = timezone.now()
        first, second = import_listings(DEMO, demo=True).records
        first = replace(first, source="tavily", provenance=Provenance.LIVE, fetched_at=now - timedelta(minutes=20),
                        availability=Availability.AVAILABLE, availability_checked_at=now - timedelta(minutes=20),
                        availability_from=self.trip.start_date, availability_to=self.trip.end_date)
        second = replace(second, source="tavily", provenance=Provenance.LIVE, fetched_at=now)
        diagnostic = (Diagnostic("Tavily", "ok", "Данные"),)
        run_search(self.organizer, self.trip.pk, demo=False, source_result=SearchResult((first,), diagnostic))
        run = run_search(self.organizer, self.trip.pk, demo=False,
                         source_result=SearchResult((second,), diagnostic), continuation=True)
        plan, = run.plans
        self.assertEqual(len(plan["items"]), 2)
        self.assertTrue(plan["estimated_price"])
        self.assertFalse(plan["verified_availability"])
        self.assertIsNone(next(item for item in plan["items"] if item["source_url"] == first.source_url)["fees"])
        SourceListing.objects.filter(source_url=first.source_url).update(fetched_at=now - timedelta(minutes=31))
        self.assertFalse(run_search(self.organizer, self.trip.pk, demo=False, continuation=True).plans)
        self.trip.planned_guests = 6
        self.trip.save(update_fields=["planned_guests"])
        self.assertFalse(run_search(self.organizer, self.trip.pk, demo=False, continuation=True).plans)

    @override_settings(TRIPFORGE_HOUSING_INDEX_DOMAINS={"example.com"})
    def test_index_keeps_licensed_static_fields_and_deduplicates_an_explicit_unit(self):
        record, _ = import_listings(DEMO, demo=True).records
        first = replace(record, address="Минск, пр-т Победителей, 12 корп. 2, кв. 8",
                        source="tavily", provenance=Provenance.LIVE, fetched_at=timezone.now(), max_guests=4)
        second = replace(first, source_url="https://other.example/other",
                         address="проспект Победителей 12 к. 2, квартира 8")
        self.assertEqual(merge_offers((first,), (second,)), (second,))
        self.assertEqual(len(merge_offers((first,), (replace(second, address="проспект Победителей 12 к. 2"),))), 2)
        run_search(self.organizer, self.trip.pk, demo=False, source_result=SearchResult((first, second)))
        indexed = HousingIndexEntry.objects.get()
        self.assertEqual(indexed.owner, self.organizer)
        self.assertEqual(indexed.facts["max_guests"]["value"], 4)
        self.assertNotIn("price", indexed.facts)
        self.assertNotIn("availability", indexed.facts)
        incomplete = replace(first, max_guests=None)
        self.assertEqual(next(reuse_facts(self.organizer, (incomplete,))).max_guests, 4)
        self.assertIsNone(next(reuse_facts(self.member, (incomplete,))).max_guests)

    def test_walking_result_is_separate_from_haversine_and_available_to_members(self):
        self.client.force_login(self.organizer)
        source = DEMO.read_bytes().replace(b"\ndemo,", b"\nmanual,")
        upload = SimpleUploadedFile("housing.csv", source, content_type="text/csv")
        self.client.post(self.url("import"), {"file": upload})
        self.client.post(self.url("search"))
        run = SearchRun.objects.get()
        with patch("accommodations.views.walking_diameter", return_value=345):
            self.assertRedirects(self.client.post(self.url("comparison_walking", run.pk, 0)),
                                 self.url("results", run.pk))
        self.assertContains(self.client.get(self.url("results", run.pk)), "Пешком по HeiGIT — до 0,345 км.")
        self.assertRedirects(self.client.post(self.url("save", run.pk, 0)), self.url("housing"))
        self.assertEqual(AccommodationPlan.objects.get().walking_max_m, 345)
        with patch("accommodations.views.walking_diameter", return_value=350):
            self.assertRedirects(self.client.post(self.url("walking")), self.url("housing"))
        plan = AccommodationPlan.objects.get()
        self.assertLess(plan.diameter_m, 300)
        self.assertEqual(plan.walking_max_m, 350)
        self.client.force_login(self.member)
        self.assertContains(self.client.get(self.url("housing")), "Пешком между объектами")
        self.assertEqual(self.client.post(self.url("walking")).status_code, 404)
        self.assertEqual(self.client.post(self.url("comparison_walking", run.pk, 0)).status_code, 404)

    @override_settings(TRIPFORGE_OVERPASS_ENABLED=True)
    def test_online_results_pass_only_supported_records_to_engine(self):
        source = import_listings(DEMO, demo=True).records
        records = tuple(replace(record, provenance=Provenance.LIVE, source="osm") for record in source)
        reference = HousingReference(
            "Hotel without price", "https://www.openstreetmap.org/node/7", records[0].type,
            None, 53.9, 27.56, None, timezone.now(),
        )
        result = SearchResult(records, (Diagnostic("osm", "ok", "Источник ответил."),), references=(reference,))
        self.client.force_login(self.organizer)
        with patch("accommodations.views.OpenStreetMapHousing.search", return_value=result) as adapter:
            response = self.client.post(self.url("search_online"))
        adapter.assert_called_once()
        run = SearchRun.objects.get()
        self.assertRedirects(response, self.url("results", run.pk))
        self.assertEqual(SourceListing.objects.count(), 2)
        self.assertEqual(run.plans[0]["total"], "371.00")
        self.assertContains(self.client.get(self.url("results", run.pk)), reference.title)
        self.assertContains(self.client.get(self.url("reference_offer", run.pk, 0)), reference.source_url)
        self.assertRedirects(self.client.post(self.url("offer"), {
            "title": "Offer", "source_url": reference.source_url, "type": "hotel",
            "capacity": "5", "price": "120.50", "price_unit": "night",
        }), self.url("housing"))
        self.assertEqual(SourceListing.objects.get(source="manual").availability, Availability.UNKNOWN)
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(self.url("search_online")).status_code, 404)

    @override_settings(BRAVE_SEARCH_API_KEY="test-value")
    def test_brave_links_are_transient(self):
        self.client.force_login(self.organizer)
        with patch("accommodations.views.discover_links", return_value=[("https://realt.by/example", "Offer")]):
            response = self.client.post(self.url("search_brave"))
        self.assertContains(response, "https://realt.by/example")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertFalse(SourceListing.objects.exists())
        self.assertFalse(SearchRun.objects.exists())

    @override_settings(TRIPFORGE_OVERPASS_ENABLED=False)
    def test_licensed_snapshot_provides_real_references_without_inventing_prices(self):
        self.client.force_login(self.organizer)
        response = self.client.post(self.url("search_online"))
        run = SearchRun.objects.get()
        self.assertRedirects(response, self.url("results", run.pk))
        self.assertTrue(run.source_references)
        self.assertTrue(all(item["source"] == "geonames" for item in run.source_references))
        self.assertFalse(SourceListing.objects.exists())
        self.assertFalse(run.plans)
