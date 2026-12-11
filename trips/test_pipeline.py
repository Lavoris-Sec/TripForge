from datetime import time, timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from collaboration.models import Notification
from itineraries.models import Place
from providers.heigit import RoutingUnavailable

from .models import PipelineRun, Trip, TripMember
from .refinement import run_next, validate


@override_settings(SECURE_SSL_REDIRECT=False, TRIPFORGE_OVERPASS_ENABLED=True, TRIPFORGE_INTELLIGENCE_ENABLED=False)
class PipelineTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="owner")
        self.member = get_user_model().objects.create_user(username="member")
        self.client.force_login(self.owner)
        today = timezone.localdate()
        self.payload = {
            "title": "Минск на выходные", "origin": "Гродно", "destination": "Минск",
            "start_date": today.isoformat(), "end_date": (today + timedelta(days=2)).isoformat(),
            "planned_guests": 2, "budget_mode": "total", "budget": "400", "housing_budget": "250",
            "transport": "car", "max_distance_m": 800, "interests": "музеи",
        }

    @override_settings(TRIPFORGE_CODEX_REFINEMENT_ENABLED=True)
    @patch("trips.refinement.codex_response")
    @patch("trips.pipeline._route", return_value=None)
    @patch("trips.pipeline._discover")
    @patch("trips.pipeline._locate", return_value=({}, None, {}))
    def test_preliminary_draft_and_local_refinement(self, locate, discover, route, codex):
        from providers.contracts import SearchResult
        from .intelligence import Discoveries

        discover.return_value = (SearchResult(), [], Discoveries(SearchResult()))
        response = self.client.post(reverse("trips:create"), {**self.payload, "generate": "1"}, follow=True)
        self.assertContains(response, "Черновик доступен")
        trip = Trip.objects.get()
        url = reverse("trips:pipeline_status", args=[trip.pk]) + "?refinement=1"
        self.assertEqual(self.client.get(url).json(), {"status": "queued", "operator_pending": False})

        def result(facts):
            return validate({"housing_choice": -1, "schedule": [{"day": 1, "activity": "walk"}],
                             "sources": [{"url": "https://realt.by/listing/1?track=2"},
                                         {"url": "https://travel.kufar.by/l/grodno/arendovat/kvartiru-na-sutki?bkcl=old&bku=1"},
                                         {"url": "https://grodno.sutochno.ru/lida/2381008?utm_source=tracking"},
                                         {"url": "https://grodno.sutochno.ru.evil.example/lida/2381008"},
                                         {"url": "https://travel.kufar.by.foreign.example/listing/1"},
                                         {"url": "https://foreign.example/listing/1"}]}, facts)

        codex.side_effect = result
        self.assertTrue(run_next())
        self.assertFalse(run_next())
        self.assertEqual(self.client.get(url).json(), {"status": "complete", "operator_pending": False})
        detail = self.client.get(reverse("trips:detail", args=[trip.pk]))
        self.assertContains(detail, "День 1 · Прогулка")
        self.assertContains(detail, 'href="https://realt.by/listing/1"')
        self.assertContains(detail, 'href="https://travel.kufar.by/l/grodno/arendovat/kvartiru-na-sutki?bkcl=rn%3A')
        self.assertNotContains(detail, "bkcl=old")
        self.assertContains(detail, 'href="https://grodno.sutochno.ru/lida/2381008"')
        self.assertContains(detail, "Суточно.ру · объявление №2381008")
        self.assertNotContains(detail, "evil.example")
        self.assertNotContains(detail, "foreign.example")
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_external_search_links_available_without_any_provider_results(self):
        for city, city_id, path in (("Гродно", "399397", "grodno"), ("Лида", "407115", "lida")):
            with self.subTest(city=city):
                create = self.client.post(reverse("trips:create"), {**self.payload, "destination": city}, follow=True)
                self.assertContains(create, "Поиск жилья на площадках")
                self.assertContains(create, "Скопировать запрос")
                fallback = create.context["housing_links"]
                kufar, realt, sutochno = (urlsplit(item["url"]) for item in fallback["sites"])
                self.assertEqual(kufar.path, f"/l/{path}/arendovat/kvartiru-na-sutki")
                self.assertTrue(parse_qs(kufar.query)["bkcl"][0].startswith("rn:"))
                self.assertEqual(realt.hostname, "realt.by")
                self.assertEqual(parse_qs(sutochno.query), {
                    "type": ["city"], "id": [city_id], "guests_adults": ["2"],
                    "occupied": [f"{self.payload['start_date']};{self.payload['end_date']}"], "term": [city],
                })
                self.assertIn(f"{city}, 2 чел.", fallback["query"])

    @patch("trips.pipeline.directions")
    @patch("trips.pipeline.geocode")
    @patch("providers.overpass._elements")
    def test_create_and_generate_with_open_data(self, elements, geocode, directions):
        geocode.side_effect = [
            {"longitude": 23.815269, "latitude": 53.698688},
            {"longitude": 27.566670, "latitude": 53.900000},
        ]
        lodging = {
            "type": "node", "id": 101, "lon": 27.56667, "lat": 53.90000,
            "tags": {"name": "Квартира", "tourism": "apartment", "capacity:persons": "2",
                     "charge": "100 BYN/night"},
        }
        museum = {
            "type": "node", "id": 102, "lon": 27.56661, "lat": 53.90001,
            "tags": {"name": "Музей", "tourism": "museum", "opening_hours": "13:00-17:00"},
        }
        elements.return_value = ([lodging, lodging, museum], timezone.now())
        directions.return_value = {"meters": 280000, "seconds": 11500, "profile": "driving-car",
                                   "points": [[23.815269, 53.698688], [27.566670, 53.9]]}

        response = self.client.post(reverse("trips:create"), {**self.payload, "generate": "1"}, follow=True)
        self.assertContains(response, "Предложения и источники жилья")
        trip = Trip.objects.get()
        run = trip.pipeline_runs.get()
        self.assertEqual(run.status, PipelineRun.Status.PARTIAL)
        self.assertEqual(Decimal(run.housing_search.plans[0]["total"]), Decimal("200"))
        self.assertEqual(len(run.housing_search.plans), 1)
        self.assertEqual(trip.housing_plan.total, Decimal("200"))
        self.assertEqual(trip.journey.route["meters"], 280000)
        self.assertEqual(trip.itinerary_days.count(), 3)
        stop = trip.itinerary_days.first().stops.get()
        self.assertEqual((stop.place.name, stop.start_time), ("Музей", time(14, 30)))
        self.assertEqual(run.budget["known_total"], "200.00")
        self.assertEqual(run.budget["unknown_activities"], 1)
        self.assertEqual(elements.call_count, 1)

    @patch("trips.pipeline.trip_discovery", side_effect=RoutingUnavailable("Timeout"))
    @patch("trips.pipeline.geocode", side_effect=RoutingUnavailable("Timeout"))
    @patch("trips.pipeline.directions", side_effect=RoutingUnavailable("Timeout"))
    def test_partial_run_keeps_existing_content_and_notifies_member(self, *_):
        self.client.post(reverse("trips:create"), self.payload)
        trip = Trip.objects.get()
        member = TripMember.objects.create(trip=trip, user=self.member)
        Place.objects.create(trip=trip, name="Моё место", cost=Decimal("10.00"))
        url = reverse("trips:generate", args=[trip.pk])
        self.assertEqual(self.client.post(url).status_code, 302)
        run = trip.pipeline_runs.get()
        self.assertEqual(run.status, PipelineRun.Status.PARTIAL)
        self.assertTrue(run.housing_search.source_references)
        self.assertFalse(run.housing_search.plans)
        self.assertEqual(run.budget["housing"], None)
        self.assertFalse(trip.journey.route)
        self.assertTrue(trip.places.filter(name="Моё место").exists())
        self.assertTrue(trip.places.filter(source="geonames").exists())
        self.assertEqual(Notification.objects.filter(member=member).count(), 1)
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(url).status_code, 404)
        status_url = reverse("trips:pipeline_status", args=[trip.pk])
        self.assertNotContains(self.client.get(status_url), "Timeout")
        self.owner.is_staff = True
        self.owner.save(update_fields=["is_staff"])
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(status_url), "Timeout")
        self.client.logout()
        self.assertEqual(self.client.get(reverse("trips:pipeline_status", args=[trip.pk])).status_code, 302)

    @patch("trips.pipeline.trip_discovery", side_effect=RoutingUnavailable("Timeout"))
    @patch("trips.pipeline.geocode", side_effect=RoutingUnavailable("Timeout"))
    @patch("trips.pipeline.exact_endpoint", return_value=None)
    @patch("trips.pipeline.directions")
    def test_combined_venue_keeps_city_search_when_the_exact_point_is_missing(self, directions, endpoint, _, discover):
        response = self.client.post(reverse("trips:create"), {
            **self.payload, "origin": "Минск", "destination": "гимназия №1 г.Гродно", "generate": "1",
        }, follow=True)
        trip = Trip.objects.get()
        self.assertEqual((trip.destination, trip.destination_point), ("Гродно", "гимназия №1"))
        self.assertEqual(discover.call_args.args[0].city, "Гродно")
        endpoint.assert_called_once()
        directions.assert_not_called()
        self.assertIsNone(trip.journey.destination_latitude)
        self.assertIsNone(trip.pipeline_runs.get().budget["known_total"])
        self.assertEqual(trip.itinerary_days.count(), 3)
        self.assertContains(response, "Не удалось подтвердить точку")
        self.assertNotContains(response, "Диагностика поиска")

    @override_settings(TRIPFORGE_PHOTON_ENABLED=True, TRIPFORGE_ADDRESS_OVERPASS_INSTANCE="dresel-europe")
    @patch("providers.endpoints._photon_features", return_value=[])
    @patch("providers.endpoints._elements")
    def test_named_osm_match_rejects_another_gymnasium_and_another_city(self, elements, _):
        from providers.endpoints import exact_endpoint

        elements.return_value = ([
            {"tags": {"name": "Гімназія №10", "addr:city": "Гродна"}, "center": {"lon": 23.88, "lat": 53.67}},
            {"tags": {"name": "Гімназія №1", "addr:city": "Брэст"}, "center": {"lon": 23.85, "lat": 53.67}},
            {"tags": {"name": "Гімназія №1 імя Карскага", "addr:city": "Гродна"},
             "center": {"lon": 23.8519256, "lat": 53.6574033}},
        ], timezone.now())

        def locate(*args, **kwargs):
            raise RoutingUnavailable("Timeout")

        self.assertEqual(exact_endpoint("Гродно", "гимназия №1", locate),
                         ([23.851926, 53.657403], "OpenStreetMap / Overpass"))

    @patch("trips.pipeline.geocode", side_effect=RoutingUnavailable("Timeout"))
    @patch("trips.pipeline.directions", side_effect=RoutingUnavailable("Timeout"))
    def test_trip_changed_during_search_skips_write(self, *_):
        self.client.post(reverse("trips:create"), self.payload)
        trip = Trip.objects.get()

        def change_during_search(*_):
            Trip.objects.filter(pk=trip.pk).update(title="Новые параметры")
            raise RoutingUnavailable("Timeout")

        with patch("trips.pipeline.trip_discovery", side_effect=change_during_search):
            self.client.post(reverse("trips:generate", args=[trip.pk]))
        run = trip.pipeline_runs.get()
        self.assertEqual(run.status, PipelineRun.Status.FAILED)
        self.assertIsNone(run.housing_search_id)
        self.assertFalse(trip.itinerary_days.exists())
