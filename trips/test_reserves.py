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

from .management.commands.run_tripforge_operator import process_next
from .models import OperatorHeartbeat, PipelineRun, Trip, TripMember, TripRole
from .operator_service import draft_snapshot, pending_requests, response_context, submit_desktop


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
        self.assertEqual(self.client.get(url).status_code, 404)
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        record = {"kind": "housing", "url": "https://example.com/object/12345", "title": "Квартира, Минск",
                  "quote": "Минск, квартира 100 BYN за ночь, до 3 гостей."}
        reserve = self.client.get(url)
        self.assertContains(reserve, "Ручной резерв поиска")
        self.assertContains(reserve, 'href="https://gemini.google.com/app"')
        self.assertContains(reserve, "data-reserve-copy")
        self.assertContains(reserve, "data-reserve-paste")
        stamp = reserve.context["form"]["draft"].value()
        payload = json.dumps({"items": [
            record, {**record, "url": "https://google.com/search?q=trip"},
        ]})
        fenced = f"```json\n{payload}\n```"
        self.assertEqual(self.client.post(url, {"source_notes": fenced, "draft": stamp}).status_code, 200)
        self.assertFalse(SourceListing.objects.filter(trip=trip).exists())
        response = self.client.post(url, {"verified": "on", "source_notes": fenced, "draft": stamp})
        self.assertRedirects(response, reverse("trips:detail", args=[trip.pk]))
        self.assertEqual(SourceListing.objects.get(trip=trip).source, "manual_reserve")
        self.assertEqual(SearchRun.objects.get(trip=trip).plans[0]["items"][0]["capacity"], 3)
        self.assertFalse(trip.pipeline_runs.exists())
        TripMember.objects.create(trip=trip, user=self.other, role=TripRole.MEMBER)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)

    @override_settings(TRIPFORGE_OPERATOR_REFINEMENT_ENABLED=True, TRIPFORGE_CODEX_REFINEMENT_ENABLED=False)
    @patch("trips.pipeline._route", return_value=None)
    @patch("trips.pipeline._discover")
    @patch("trips.pipeline._locate", return_value=({}, None, {}))
    def test_operator_updates_visitor_draft_without_a_chat_link(self, locate, discover, route):
        from providers.contracts import SearchResult
        from .intelligence import Discoveries

        discover.return_value = (SearchResult(), [], Discoveries(SearchResult()))
        trip = self.create_trip()
        self.other.is_staff = True
        self.other.save(update_fields=["is_staff"])
        TripMember.objects.create(trip=trip, user=self.other, role=TripRole.MEMBER)
        self.client.post(reverse("trips:generate", args=[trip.pk]))
        detail = reverse("trips:detail", args=[trip.pk])
        reserve_url = reverse("trips:manual_reserve", args=[trip.pk])
        queue_url = reverse("trips:operator_queue")
        status_url = reverse("trips:pipeline_status", args=[trip.pk]) + "?refinement=1"
        self.assertEqual(self.client.get(status_url).json(), {"status": "", "operator_pending": True})
        self.assertContains(self.client.get(detail), "Уточняем варианты и план")
        self.assertNotContains(self.client.get(detail), reserve_url)
        self.assertEqual(self.client.get(queue_url).status_code, 404)
        self.assertEqual(self.client.get(reserve_url).status_code, 404)
        staff = Client()
        staff.force_login(self.other)
        self.assertContains(staff.get(queue_url), reserve_url)
        stamp = staff.get(reserve_url).context["form"]["draft"].value()
        self.assertEqual(self.client.post(reserve_url, {"draft": stamp}).status_code, 404)
        self.assertEqual(staff.post(reserve_url, {"draft": "invalid", "verified": "on",
                                                "source_notes": '{"items":[]}'}).status_code, 200)
        record = {"kind": "housing", "url": "https://example.com/object/12345", "title": "Квартира, Минск",
                  "quote": "Минск, квартира 100 BYN за ночь, до 3 гостей."}
        response = staff.post(reserve_url, {"draft": stamp, "verified": "on", "source_notes": json.dumps({"items": [record]})})
        self.assertRedirects(response, detail)
        self.assertEqual(self.client.get(status_url).json(), {"status": "complete", "operator_pending": False})
        self.assertContains(self.client.get(detail), "Сравнение размещения")
        self.assertNotContains(staff.get(queue_url), reserve_url)
        self.assertEqual(PipelineRun.objects.get(trip=trip).housing_search.plans[0]["items"][0]["capacity"], 3)

    @override_settings(TRIPFORGE_OPERATOR_REFINEMENT_ENABLED=True, TRIPFORGE_CODEX_REFINEMENT_ENABLED=False)
    @patch("trips.pipeline._route", return_value=None)
    @patch("trips.pipeline._discover")
    @patch("trips.pipeline.geocode", side_effect=RoutingUnavailable("offline"))
    def test_desktop_operator_accepts_queue_before_slow_providers_and_without_staff(self, geocode, discover, route):
        from providers.contracts import SearchResult
        from .intelligence import Discoveries

        discover.return_value = (SearchResult(), [], Discoveries(SearchResult()))
        OperatorHeartbeat.objects.create(pk=1, seen_at=timezone.now())
        self.form["destination"] = "Коссово"
        trip = self.create_trip()
        generate_url = reverse("trips:generate", args=[trip.pk])
        detail = reverse("trips:detail", args=[trip.pk])
        self.assertRedirects(self.client.post(generate_url), detail)
        self.assertRedirects(self.client.post(generate_url), detail)
        geocode.assert_not_called()
        run, = pending_requests()
        self.assertEqual(run.status, PipelineRun.Status.QUEUED)
        self.assertContains(self.client.get(detail), "Поиск скоро начнётся")
        self.assertEqual(self.client.get(reverse("trips:operator_queue")).status_code, 404)
        self.assertIn("Коссово", response_context(trip, "housing"))
        self.assertNotIn(self.user.username, response_context(trip, "housing"))
        snapshot = draft_snapshot(trip, run)
        with self.assertRaisesMessage(ValueError, "Дождитесь предварительного расчёта"):
            submit_desktop(run.pk, snapshot, "{}", verified=True)

        self.assertTrue(process_next())
        run.refresh_from_db()
        self.assertEqual(run.status, PipelineRun.Status.PARTIAL)
        self.assertEqual(str(trip.journey.destination_longitude), "25.155400")
        self.assertTrue(run.operator_pending)
        record = {"kind": "housing", "url": "https://example.com/object/859", "title": "Квартира, Коссово",
                  "quote": "Коссово, квартира 100 BYN за ночь, до 3 гостей."}
        self.assertEqual(submit_desktop(run.pk, snapshot, json.dumps({"items": [record]}), verified=True), ([], False))
        page = self.client.get(detail)
        self.assertContains(page, "Сравнение размещения")
        self.assertNotContains(page, "gemini.google.com")
        self.assertFalse(pending_requests().exists())

    def test_operator_retains_reference_without_price_and_reports_missing_fields(self):
        self.form["destination"] = "Коссово"
        trip = self.create_trip()
        run = PipelineRun.objects.create(trip=trip, requested_by=self.user, operator_pending=True,
                                         status=PipelineRun.Status.PARTIAL)
        record = {"kind": "housing", "url": "https://grodno.sutochno.ru/kossovo/1234567",
                  "title": "Apartment in Kossovo", "quote": "Kossovo. Two separate beds."}
        wrong_city = {**record, "quote": "Минск. Квартира, 100 BYN за ночь, до 3 гостей."}
        messages, pending = submit_desktop(
            run.pk, draft_snapshot(trip, run), json.dumps({"items": [record, wrong_city]}), verified=True,
        )
        self.assertFalse(pending)
        self.assertIn("не хватает: цена, период оплаты, вместимость", messages[0])
        self.assertIn("нет названия города", messages[1])
        self.assertFalse(SourceListing.objects.filter(trip=trip).exists())
        self.assertContains(self.client.get(reverse("trips:detail", args=[trip.pk])), record["url"])

    def test_operator_accepts_explicit_english_nightly_price_and_guest_count(self):
        self.form["destination"] = "Коссово"
        trip = self.create_trip()
        run = PipelineRun.objects.create(trip=trip, requested_by=self.user, operator_pending=True,
                                         status=PipelineRun.Status.PARTIAL)
        record = {"kind": "housing", "url": "https://grodno.sutochno.ru/kossovo/1234567",
                  "title": "Apartment in Kosava", "quote": "Kosava. 100 BYN per night. Designed for one or two people."}
        self.assertEqual(submit_desktop(
            run.pk, draft_snapshot(trip, run), json.dumps({"items": [record]}), verified=True,
        ), ([], False))
        self.assertEqual(SourceListing.objects.get(trip=trip).capacity, 2)

    def test_operator_retains_verified_hotel_link_without_inventing_a_nightly_rate(self):
        self.form["destination"] = "Коссово"
        trip = self.create_trip()
        run = PipelineRun.objects.create(trip=trip, requested_by=self.user, operator_pending=True,
                                         status=PipelineRun.Status.PARTIAL)
        url = "https://zamok-kossovo.by/en/posetitelyam/pitanie-i-prozhivanie/otel-puslovskikh/"
        entry = {"kind": "housing", "url": url, "title": "Hotel Puslowski — Junior suite",
                 "quote": "Kossovo. Designed for one or two people. Cost - 265.00 BYN."}
        wrong_path = {**entry, "url": "https://zamok-kossovo.by/en/novosti/"}
        notes, pending = submit_desktop(
            run.pk, draft_snapshot(trip, run), json.dumps({"items": [entry, wrong_path]}), verified=True,
        )
        self.assertFalse(pending)
        self.assertEqual(notes[0], "№1: ссылка сохранена справочно. для расчёта не хватает: период оплаты")
        self.assertIn("ссылка не сохранена", notes[1])
        self.assertFalse(SourceListing.objects.filter(trip=trip).exists())
        page = self.client.get(reverse("trips:detail", args=[trip.pk]))
        self.assertContains(page, url)
        self.assertNotContains(page, wrong_path["url"])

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
