import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import httpx

from .contracts import Availability, Provenance, SearchCriteria, SearchResult
from .imports import import_listings, public_url
from .http import ProviderResponseError, fetch_json
from .search import ProviderUnavailable, SearchService, build_search_query

DEMO = Path(__file__).parent / "fixtures" / "housing_demo.csv"


class ImportTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.row = {
            "source": "kufar", "source_url": "https://re.kufar.by/item/1",
            "title": "Квартира", "type": "apartment", "city": "Минск",
            "price": "95,50", "currency": "BYN", "price_unit": "night",
        }

    def write_json(self, rows):
        path = self.directory / "offers.json"
        path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        return path

    def test_csv_demo(self):
        result = import_listings(DEMO, demo=True)
        self.assertTrue(result.complete)
        self.assertEqual(len(result.records), 2)
        self.assertEqual(result.records[0].price, Decimal("80.50"))
        self.assertEqual(result.records[0].provenance, Provenance.DEMO)
        self.assertEqual(import_listings(DEMO).records[0].provenance, Provenance.DEMO)

    def test_partial_json_import_and_unknown_values(self):
        result = import_listings(self.write_json([
            dict(self.row, availability="available", provenance="live"),
            dict(self.row, price="NaN"),
            dict(self.row, source_url="https://re.kufar.by/item/2", latitude="53.9"),
        ]))
        record, = result.records
        self.assertFalse(result.complete)
        self.assertEqual(record.price, Decimal("95.50"))
        self.assertEqual(record.provenance, Provenance.IMPORT)
        self.assertEqual(record.availability, Availability.UNKNOWN)
        self.assertIsNone(record.capacity)
        self.assertIsNone(record.fees)
        self.assertIsNotNone(record.fetched_at.tzinfo)
        self.assertEqual([diagnostic.row for diagnostic in result.diagnostics], [2, 3])

    def test_duplicates_by_url_but_not_address(self):
        result = import_listings(self.write_json([
            dict(self.row, address="Мира 1"),
            dict(self.row, source="other", source_url=self.row["source_url"] + "#details"),
            dict(self.row, address="Мира 1", source_url="https://re.kufar.by/item/2"),
        ]))
        self.assertEqual(len(result.records), 2)
        self.assertEqual(result.diagnostics[0].code, "duplicate")
        self.assertTrue(result.complete)

    def test_duplicates_by_external_id(self):
        result = import_listings(self.write_json([
            dict(self.row, external_id="7"),
            dict(self.row, external_id="7", source_url="https://re.kufar.by/item/7"),
        ]))
        self.assertEqual(len(result.records), 1)

    def test_invalid_csv_schema(self):
        path = self.directory / "bad.csv"
        path.write_text("source,source_url\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "заголовки"):
            import_listings(path)

    def test_display_links(self):
        for value in [
            "javascript:alert(1)", "https://user:pass@example.org",
            "https://192.168.1.1/page", "https://host.local/page",
            "https://example.org:8080/", "https://[::1]/",
        ]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                public_url(value)
        self.assertEqual(public_url("https://Example.org/a?page=1#s"), "https://example.org/a?page=1")


class SearchTests(TestCase):
    def setUp(self):
        self.criteria = SearchCriteria("  Минск  ", date(2027, 1, 2), date(2027, 1, 4), 5)

    def test_search_query_encodes_parameters(self):
        query, url = build_search_query(self.criteria)
        self.assertEqual(parse_qs(urlsplit(url).query), {"q": [query]})
        self.assertIn("гостей: 5", query)

    def test_rejects_reversed_dates(self):
        with self.assertRaises(ValueError):
            SearchCriteria("Минск", date(2027, 1, 4), date(2027, 1, 2), 5)

    def test_partial_results_and_expiring_cache(self):
        good = Mock(source="ready")
        good.search.return_value = import_listings(DEMO, demo=True)
        bad = Mock(source="down")
        bad.search.side_effect = ProviderUnavailable("private details")
        service = SearchService((good, bad), ttl_seconds=10)
        with patch("providers.search.monotonic", return_value=100) as clock:
            first = service.search(self.criteria)
            second = service.search(self.criteria)
            self.assertFalse(first.complete)
            self.assertEqual(len(second.records), 2)
            self.assertEqual(first.records, second.records)
            self.assertEqual([item.code for item in second.diagnostics], ["cached", "unavailable"])
            self.assertNotIn("private details", repr(second))
            good.search.assert_called_once_with(self.criteria)
            self.assertEqual(bad.search.call_count, 2)
            clock.return_value = 110
            service.search(self.criteria)
            self.assertEqual(good.search.call_count, 2)

    def test_incomplete_adapter_is_not_cached(self):
        adapter = Mock(source="partial")
        adapter.search.return_value = SearchResult(complete=False)
        service = SearchService((adapter,))
        self.assertFalse(service.search(self.criteria).complete)
        self.assertFalse(service.search(self.criteria).complete)
        self.assertEqual(adapter.search.call_count, 2)


class TransportTests(TestCase):
    def test_redirect_is_rejected_without_second_request(self):
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(302, headers={"Location": "https://example.net/"})

        transport = httpx.MockTransport(respond)
        with patch("providers.http.httpx.HTTPTransport", return_value=transport):
            with self.assertRaises(ProviderResponseError) as rejected:
                fetch_json("GET", "https://example.org/", timeout=1)
        self.assertEqual(rejected.exception.status, 302)
        self.assertEqual(len(requests), 1)

    def test_oversized_reply_is_rejected(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b" " * 10))
        with patch("providers.http.httpx.HTTPTransport", return_value=transport), patch("providers.http.MAX_RESPONSE_BYTES", 8):
            with self.assertRaises(ProviderResponseError):
                fetch_json("GET", "https://example.org/", timeout=1)
