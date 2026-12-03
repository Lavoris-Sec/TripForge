from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import ProviderState
from providers import billing, evidence, exa, firecrawl, geoapify, locationiq, serper, tavily
from providers.contracts import SearchCriteria
from providers.endpoints import exact_endpoint
from providers.heigit import RoutingUnavailable
from providers.http import ProviderResponseError

from .models import SearchCounter, Trip, TripMember
from .pipeline import generate


@override_settings(EXA_API_KEY="fixture-exa", SERPER_API_KEY="fixture-serper", GEOAPIFY_API_KEY="fixture-geo",
                   LOCATIONIQ_API_KEY="fixture-geocoder", FIRECRAWL_API_KEY="fixture-fire",
                   TRIPFORGE_FIRECRAWL_DOMAINS={"example.com"}, TRIPFORGE_PHOTON_ENABLED=False,
                   TRIPFORGE_OVERPASS_ENABLED=False, NOMINATIM_ENABLED=False, DADATA_API_KEY="")
class ProviderFallbackTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    @patch("providers.billing.fetch_json")
    def test_serper_lifetime_rejection_rolls_back_daily_reservation(self, fetch):
        SearchCounter.objects.create(pk="provider:serper:all", used=billing.LIMITS["serper"]["lifetime"])
        with self.assertRaises(ProviderResponseError) as raised:
            serper.search("Брест")
        self.assertEqual(raised.exception.reason, "local_lifetime_limit")
        self.assertFalse(SearchCounter.objects.filter(pk__startswith="provider:serper:").exclude(pk="provider:serper:all").exists())
        fetch.assert_not_called()

    @patch("providers.billing.fetch_json", side_effect=ProviderResponseError(429, retry_after=180))
    def test_rate_limit_pauses_only_the_affected_provider(self, fetch):
        with self.assertRaises(ProviderResponseError):
            exa.search("Гродно жильё")
        with self.assertRaises(ProviderResponseError) as caught:
            exa.search("Брест жильё")
        self.assertEqual(caught.exception.reason, "http_429")
        state = ProviderState.objects.get(pk="exa")
        self.assertEqual((state.requests, state.errors), (1, 1))
        self.assertGreater(state.disabled_until, timezone.now() + timedelta(seconds=175))
        fetch.side_effect = None
        fetch.return_value = {"organic": [{"link": "https://example.com/10000", "title": "Брест", "snippet": "Гостиница"}]}
        hit, = serper.search("Брест")
        self.assertEqual(hit.provider, "serper")
        self.assertEqual(fetch.call_args.kwargs["payload"]["gl"], "by")

    @patch("providers.billing.fetch_json")
    def test_firecrawl_domain_and_final_url_must_match(self, fetch):
        now = timezone.now()
        self.assertIsNone(firecrawl.extract(tavily.SearchHit("https://other.example.com/10000", "", "", now)))
        fetch.assert_not_called()
        fetch.return_value = {"success": True, "data": {"markdown": "90 BYN за ночь",
                            "metadata": {"url": "https://other.example.com/10000"}}}
        hit = tavily.SearchHit("https://example.com/10000", "Квартира", "Минск", now)
        self.assertIsNone(firecrawl.extract(hit))
        fetch.return_value["data"]["metadata"]["url"] = hit.url
        self.assertEqual(firecrawl.extract(hit).enrichment, "firecrawl")

    def test_explicit_discount_expiry_is_checked_without_gemini(self):
        today = timezone.localdate()
        criteria = SearchCriteria("Брест", today, today + timedelta(days=2), 2)
        end = today + timedelta(days=3)
        hit = tavily.SearchHit("https://example.com/discount/101", "Скидка в Бресте",
                               f"Акция действует до {end:%d.%m.%Y}.", timezone.now(), provider="serper")
        card, _, _, deal = evidence.verify_hit(criteria, hit, {"activities"}, {})
        self.assertEqual(deal["valid_until"], end)
        self.assertEqual(deal["terms"], "")
        self.assertIsNone(card["evidence"])

    @patch("providers.geoapify._features")
    @patch("providers.locationiq._request")
    def test_building_validation_rejects_wrong_country_corpus_and_conflicts(self, location, geo):
        original = {"city": "Минск", "street": "Вуліца Кісялёва", "housenumber": "8к2",
                    "country_code": "by", "result_type": "building", "rank": {"match_type": "full_match"},
                    "lon": 27.55, "lat": 53.91}
        geo.return_value = [{"properties": {**original, **variation}} for variation in (
            {"country_code": "ru"}, {"housenumber": "8"}, {}, {"lat": 53.95},
        )]
        location.return_value = [{"class": "building", "lon": "27.55", "lat": "53.91", "address": {
            "country_code": "by", "city": "Мінск", "house_number": "8к2", "road": "Вуліца Кісялёва",
        }}]
        label = "вуліца Кісялёва 8 корп. 2"
        self.assertIsNone(geoapify.locate("Минск", label, is_address=True, matches_name=lambda _: False))
        with patch("providers.endpoints.geocode", side_effect=RoutingUnavailable("timeout")) as unavailable:
            match = exact_endpoint("Минск", label, locate=unavailable)
        # A non-result from HeiGIT plus conflicting Geoapify results must fall through.
        self.assertEqual(match, ([27.55, 53.91], "LocationIQ / OpenStreetMap"))
        location.return_value = location.return_value[0]
        self.assertIsNone(locationiq.reverse([27.55, 53.95], "Минск", label))

    @override_settings(SECURE_SSL_REDIRECT=False)
    @patch("providers.geoapify._features")
    def test_autocomplete_returns_signed_building_after_selection(self, geo):
        user = get_user_model().objects.create_user("suggestions")
        self.client.force_login(user)
        geo.return_value = [{"properties": {"city": "Брест", "formatted": "улица Кирова 118, Брест",
                                           "street": "улица Кирова", "housenumber": "118", "country_code": "by",
                                           "lon": 23.67, "lat": 52.08, "result_type": "building"}}]
        url = reverse("trips:address_suggestions")
        row, = self.client.post(url, {"q": "Кирова 118", "city": "Брест"}).json()["items"]
        self.assertTrue(self.client.post(url, {"selection": row["selection"]}).json()["point"])
        self.assertNotIn("type", geo.call_args.args[1])

    @override_settings(TRIPFORGE_INTELLIGENCE_ENABLED=True, TAVILY_API_KEY="fixture", GEMINI_API_KEY="")
    @patch("providers.tavily.fetch_json", side_effect=ProviderResponseError(432))
    @patch("providers.exa.search", side_effect=ProviderResponseError(503))
    @patch("providers.serper.search")
    @patch("providers.geoapify.nearby", return_value=())
    @patch("trips.pipeline.directions", side_effect=RoutingUnavailable("timeout"))
    @patch("providers.geoapify.directions", return_value={"meters": 200000, "seconds": 9000, "points": [[27, 53], [23, 53]],
                                                         "source": "Geoapify / OpenStreetMap"})
    @patch("trips.pipeline.geocode", side_effect=RoutingUnavailable("timeout"))
    def test_draft_survives_tavily_exa_and_heigit_failures(self, _, route, _primary, _places, search, exa_search, tavily_search):
        user = get_user_model().objects.create_user("organizer")
        today = timezone.localdate()
        trip = Trip.objects.create(title="Брест", origin="Минск", destination="Брест", start_date=today,
                                   end_date=today + timedelta(days=2), planned_guests=2, transport="car",
                                   budget_mode="total", budget=600, housing_budget=300)
        TripMember.objects.create(trip=trip, user=user, role="organizer")
        hit = tavily.SearchHit("https://example.com/10000", "Квартира в Бресте",
                               "Квартира в Бресте за 60 BYN за ночь, до 3 гостей.", timezone.now(), provider="serper")
        search.side_effect = [(hit,), ()]
        run = generate(user, trip.pk, mode="fast")
        self.assertEqual(run.budget["housing"], "120.00")
        self.assertEqual(trip.source_listings.get().source, "serper")
        self.assertEqual(trip.itinerary_days.count(), 3)
        self.assertEqual(trip.journey.route["source"], geoapify.ATTRIBUTION)
        self.assertTrue(route.called and exa_search.called and tavily_search.called)
