import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accommodations.models import SearchRun, SourceListing
from core.models import ProviderGate
from providers import dadata, nominatim, tavily
from providers.endpoints import exact_endpoint
from providers.fallback import FallbackManager
from providers.heigit import RoutingUnavailable
from providers.http import ProviderResponseError

from .models import Trip, TripMember, TripRole


@override_settings(SECURE_SSL_REDIRECT=False)
class ReserveTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = get_user_model().objects.create_user(username="reserve")
        self.other = get_user_model().objects.create_user(username="other")
        self.client.force_login(self.user)
        today = timezone.localdate()
        self.form = {
            "title": "Проверка резервов", "origin": "Гродно", "destination": "Минск",
            "start_date": today.isoformat(), "end_date": (today + timedelta(days=2)).isoformat(),
            "planned_guests": 2, "budget_mode": "total", "budget": 600, "housing_budget": 480,
            "transport": "car", "max_distance_m": 800,
        }

    def create_trip(self):
        self.client.post(reverse("trips:create"), self.form)
        return Trip.objects.get()

    @override_settings(DADATA_API_KEY="test-dadata")
    @patch("providers.dadata.fetch_json")
    def test_suggestions_scope_confirmation_and_coordinate_validation(self, fetch):
        address = "Беларусь, г Минск, ул Киселёва, 8"
        row = {"unrestricted_value": address, "data": {"country_iso_code": "BY", "city": "Минск",
                                                      "geo_lat": "53.91", "geo_lon": "27.55", "qc_geo": "0"}}
        foreign = {"unrestricted_value": address, "data": {"country_iso_code": "RU", "city": "Минск"}}
        wrong_city = {"unrestricted_value": address, "data": {"country_iso_code": "BY", "city": "Брест"}}
        fetch.side_effect = [{"suggestions": [foreign, wrong_city, row]}, {"suggestions": [row]}]
        url = reverse("trips:address_suggestions")
        item, = self.client.post(url, {"q": "Киселёва, 8, кв 12", "city": "Минск"}).json()["items"]
        self.assertNotIn("кв", fetch.call_args.kwargs["payload"]["query"])
        self.assertIsNone(dadata.confirm(item["selection"], self.other.pk))
        token = self.client.post(url, {"selection": item["selection"]}).json()["point"]
        self.assertTrue(token)
        self.assertEqual(fetch.call_args.kwargs["payload"]["count"], 1)
        self.assertEqual(fetch.call_args.kwargs["payload"]["query"], address)
        self.assertIsNone(dadata.selected_point(token, self.user.pk, "Минск", "ул Киселёва, 80"))
        self.assertNotContains(self.client.get(reverse("trips:create")), "test-dadata")
        self.client.post(reverse("trips:create"), {
            **self.form, "destination_point": item["value"], "destination_choice": token,
        })
        self.assertEqual(float(Trip.objects.get().journey.destination_latitude), 53.91)
        blocked = Client(enforce_csrf_checks=True)
        blocked.force_login(self.user)
        self.assertEqual(blocked.post(url, {"q": "Киселёва", "city": "Минск"}).status_code, 403)

    @override_settings(DADATA_API_KEY="test-dadata")
    @patch("providers.dadata.fetch_json")
    def test_dadata_city_precision_does_not_confirm_a_house(self, fetch):
        fetch.return_value = {"suggestions": [{
            "unrestricted_value": "Беларусь, г Минск, ул Киселёва, 8",
            "data": {"country_iso_code": "BY", "city": "Минск", "geo_lat": "53.9", "geo_lon": "27.5", "qc_geo": "4"},
        }]}
        result, = dadata.suggestions("Киселёва 8", "Минск", self.user.pk)
        self.assertIsNone(dadata.confirm(result["selection"], self.user.pk))

    @override_settings(NOMINATIM_ENABLED=True, NOMINATIM_BASE_URL="https://nominatim.example.com",
                       NOMINATIM_USER_AGENT="TripForge/2.0 maintainers@example.com", TRIPFORGE_PHOTON_ENABLED=True)
    @patch("providers.nominatim.fetch_json")
    @patch("providers.endpoints.photon_address", return_value=None)
    def test_last_geocoder_checks_corpus_city_type_and_reuses_cache(self, _, fetch):
        expected = {"country_code": "by", "city": "Мінск", "road": "Вуліца Кісялёва", "house_number": "8к2"}
        valid = {"address": expected, "category": "building", "addresstype": "building", "lat": "53.91", "lon": "27.55"}
        fetch.return_value = [
            {**valid, "address": {**expected, "house_number": "8"}, "lat": "53.99"},
            {**valid, "address": {**expected, "city": "Гродно"}, "lat": "53.69"},
            {**valid, "category": "highway", "addresstype": "road", "lat": "53.91", "lon": "27.70"},
            valid,
        ]
        def disabled(*args, **kwargs):
            raise RoutingUnavailable("offline")

        with patch("providers.endpoints._catalog_aliases"):
            result = exact_endpoint("Минск", "вуліца Кісялёва 8 корп. 2", locate=disabled)
        self.assertEqual(result, ([27.55, 53.91], "Nominatim / OpenStreetMap"))
        def locate(label):
            return nominatim.locate("Минск", label, is_address=True, matches_name=lambda name: False)
        self.assertEqual(locate("вуліца Кісялёва 8 корп. 2"), [27.55, 53.91])
        self.assertIsNone(locate("вуліца Кісялёва 10"))
        self.assertTrue(ProviderGate.objects.filter(pk="nominatim", next_allowed_at__gt=timezone.now()).exists())
        fetch.assert_called_once()

    @override_settings(NOMINATIM_ENABLED=True, NOMINATIM_BASE_URL="https://nominatim.openstreetmap.org",
                       NOMINATIM_USER_AGENT="TripForge/2.0 maintainers@example.com")
    @patch("providers.nominatim.fetch_json")
    def test_public_service_is_excluded(self, fetch):
        self.assertIsNone(nominatim.locate("Минск", "музей", is_address=False, matches_name=lambda name: True))
        fetch.assert_not_called()

    def test_fallback_is_bounded_and_self_reference_does_not_loop(self):
        fallback = FallbackManager(attempts=2, seconds=2)
        self.assertEqual(fallback.attempt("coordinates", "a", lambda: fallback.attempt(
            "coordinates", "a", lambda: self.fail("recursive provider"),
        )), None)
        self.assertEqual(fallback.attempt("coordinates", "b", lambda: [1, 2]), [1, 2])
        self.assertEqual(fallback.attempt("coordinates", "b", lambda: self.fail("repeated provider")), [1, 2])
        self.assertIsNone(fallback.attempt("new_gap", "c", lambda: self.fail("exceeded budget")))

    def test_manual_reserve_updates_housing_without_regenerating_draft(self):
        trip = self.create_trip()
        url = reverse("trips:manual_reserve", args=[trip.pk])
        record = {"kind": "housing", "url": "https://example.com/object/12345", "title": "Квартира, Минск",
                  "quote": "Минск, квартира 100 BYN за ночь, до 3 гостей."}
        self.assertContains(self.client.get(url), "Ручной резерв поиска")
        response = self.client.post(url, {"verified": "on", "source_notes": json.dumps({"items": [
            record, {**record, "url": "https://google.com/search?q=trip"},
        ]})})
        self.assertRedirects(response, reverse("trips:detail", args=[trip.pk]))
        self.assertEqual(SourceListing.objects.get(trip=trip).source, "manual_reserve")
        self.assertEqual(SearchRun.objects.get(trip=trip).plans[0]["items"][0]["capacity"], 3)
        self.assertFalse(trip.pipeline_runs.exists())
        TripMember.objects.create(trip=trip, user=self.other, role=TripRole.MEMBER)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)

    @override_settings(TRIPFORGE_INTELLIGENCE_ENABLED=True, TAVILY_API_KEY="fixture-tavily",
                       TRIPFORGE_OVERPASS_ENABLED=False)
    @patch("trips.pipeline.directions", side_effect=RoutingUnavailable("timeout"))
    @patch("trips.pipeline.geocode", side_effect=RoutingUnavailable("timeout"))
    @patch("providers.tavily.fetch_json", side_effect=ProviderResponseError(status=432))
    def test_exhausted_tavily_switches_to_reference_data_and_preserves_existing_places(self, fetch, *_):
        from itineraries.models import Place

        trip = self.create_trip()
        place = Place.objects.create(trip=trip, name="Место организатора")
        self.client.post(reverse("trips:generate", args=[trip.pk]))
        run = trip.pipeline_runs.get()
        self.assertTrue(run.housing_search.source_references)
        self.assertIn("provider_quota", {diagnostic["code"] for diagnostic in run.housing_search.source_diagnostics})
        self.assertTrue(trip.places.filter(pk=place.pk).exists())
        fetch.assert_called_once()
