from datetime import date, datetime, timezone
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from .brave import discover_links
from .contracts import Availability, SearchCriteria
from .http import ProviderResponseError
from .overpass import OpenStreetMapHousing, nearby_sights


class OnlineProviderTests(SimpleTestCase):
    def setUp(self):
        self.criteria = SearchCriteria("Минск", date(2027, 1, 2), date(2027, 1, 4), 5)
        cache.clear()
        self.addCleanup(cache.clear)

    @override_settings(TRIPFORGE_OVERPASS_ENABLED=True, TRIPFORGE_OVERPASS_INSTANCE="private-coffee")
    def test_overpass_cache_preserves_timestamp_and_unpriced_hotels_remain_references(self):
        def place(identifier, category, **tags):
            return {"type": "node", "id": identifier, "lon": 27.56, "lat": 53.90,
                    "tags": {"name": str(identifier), "tourism": category, **tags}}

        payload = {"elements": [
            place(1, "hotel", charge="120 BYN/night", **{"capacity:persons": "80"}),
            place(2, "apartment", charge="90.25 BYN/night", **{"capacity:persons": "5"}),
            place(3, "apartment"),
        ]}
        adapter = OpenStreetMapHousing()
        with patch("providers.overpass.fetch_json", return_value=payload) as fetch:
            initial = adapter.search(self.criteria)
            cached = adapter.search(self.criteria)
        fetch.assert_called_once()
        self.assertEqual(len(initial.records), 1)
        self.assertEqual(initial.records[0].availability, Availability.UNKNOWN)
        self.assertEqual(len(initial.references), 2)
        self.assertEqual(initial, cached)

    @override_settings(TRIPFORGE_OVERPASS_ENABLED=True, TRIPFORGE_OVERPASS_INSTANCE="private-coffee")
    def test_overpass_places_use_multiple_interests_and_report_quota(self):
        with patch("providers.overpass.fetch_json", side_effect=ProviderResponseError(429)) as fetch:
            result = OpenStreetMapHousing().search(self.criteria)
        self.assertFalse(result.complete)
        self.assertIn("429", result.diagnostics[0].message)
        fetch.assert_called_once()
        cache.clear()
        with patch("providers.overpass._elements", return_value=([], datetime.now(timezone.utc))) as query:
            self.assertEqual(nearby_sights(city="Минск", interests="парк и музей"), [])
        self.assertIn('["leisure"', query.call_args.args[0])
        self.assertIn('["tourism"="museum"]', query.call_args.args[0])

    @override_settings(BRAVE_SEARCH_API_KEY="test-value")
    def test_brave_restricts_results_to_housing_sources(self):
        payload = {"web": {"results": [
            {"url": "https://realt.by/foo", "title": "Offer"},
            {"url": "https://realt.by/foo#repeat", "title": "Duplicate"},
            {"url": "https://realt.by.example.net/other", "title": "Other"},
        ]}}
        with patch("providers.brave.fetch_json", return_value=payload):
            self.assertEqual(discover_links(self.criteria), [("https://realt.by/foo", "Offer")])
