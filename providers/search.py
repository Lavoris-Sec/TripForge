"""Combine adapter results and generate the manual search fallback."""

from time import monotonic
from urllib.parse import urlencode

from .contracts import Diagnostic, Listing, ListingAdapter, SearchCriteria, SearchResult


class ProviderUnavailable(Exception):
    """Raised by adapters for expected provider failures."""


class SearchService:
    def __init__(
        self, adapters: tuple[ListingAdapter, ...], ttl_seconds: int = 300,
        max_entries: int = 128,
    ):
        if ttl_seconds < 0 or max_entries < 1:
            raise ValueError("Некорректные настройки кеша поиска.")
        if len({adapter.source for adapter in adapters}) != len(adapters):
            raise ValueError("Источники поиска должны иметь уникальные имена.")
        self.adapters = adapters
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self.cache: dict[tuple[str, SearchCriteria], tuple[float, SearchResult]] = {}

    def search(self, criteria: SearchCriteria) -> SearchResult:
        records, diagnostics = [], []
        complete = True
        for adapter in self.adapters:
            key = adapter.source, criteria
            cached = self.cache.get(key)
            if cached and cached[0] > monotonic():
                result = cached[1]
                diagnostics.append(Diagnostic(adapter.source, "cached", "Результат из кеша."))
            else:
                self.cache.pop(key, None)
                try:
                    result = adapter.search(criteria)
                except (ProviderUnavailable, TimeoutError):
                    diagnostics.append(Diagnostic(adapter.source, "unavailable", "Источник недоступен."))
                    complete = False
                    continue
                if self.ttl_seconds and result.complete:
                    if len(self.cache) >= self.max_entries:
                        self.cache.pop(next(iter(self.cache)))
                    self.cache[key] = monotonic() + self.ttl_seconds, result
            records.extend(result.records)
            diagnostics.extend(result.diagnostics)
            complete = complete and result.complete
        unique = tuple(record for record, duplicate in mark_duplicates(records) if not duplicate)
        if len(unique) != len(records):
            diagnostics.append(Diagnostic("search", "duplicates", "Повторяющиеся предложения пропущены."))
        return SearchResult(unique, tuple(diagnostics), complete)


def mark_duplicates(records: list[Listing]):
    """Use source IDs and exact normalized URLs as independent identity signals."""
    seen_ids, seen_urls = set(), set()
    for record in records:
        key = (record.source, record.external_id) if record.external_id else None
        duplicate = key in seen_ids or record.source_url in seen_urls
        if key:
            seen_ids.add(key)
        seen_urls.add(record.source_url)
        yield record, duplicate


def build_search_query(criteria: SearchCriteria) -> tuple[str, str]:
    query = (
        f"Жильё посуточно {criteria.city}, Беларусь, "
        f"заезд {criteria.check_in:%d.%m.%Y}, выезд {criteria.check_out:%d.%m.%Y}, "
        f"гостей: {criteria.guests}. Покажи ссылки на первоисточники, цену в BYN "
        "и вместимость. Отмечай неизвестные сборы и доступность."
    )
    return query, "https://www.google.com/search?" + urlencode({"q": query})
