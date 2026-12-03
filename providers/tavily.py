"""Use the documented Search endpoint with one credit per network attempt."""

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from html import unescape

from django.conf import settings
from django.core.cache import cache
from django.db import OperationalError, transaction
from django.db.models import F
from django.utils import timezone
from django.utils.html import strip_tags

from trips.models import SearchCounter

from .http import ProviderResponseError, fetch_json
from .imports import public_url

ENDPOINT = "https://api.tavily.com/search"
PRICE_MARKER = re.compile(r"\d[\d ,.]{0,10}\s*(?:BYN|₽|бел\.?\s*руб)", re.I)


class SearchUnavailable(Exception):
    pass


@dataclass(frozen=True)
class SearchHit:
    url: str
    title: str
    text: str
    fetched_at: datetime
    published: str | None = None


def plain_text(value, limit):
    if not isinstance(value, str):
        return ""
    return " ".join(strip_tags(unescape(value[:limit * 3])).split())[:limit]


@transaction.atomic
def reserve_credit(trip_id):
    month = timezone.now().strftime("%Y-%m")
    for key, limit in (
        (f"month:{month}", settings.TRIPFORGE_SEARCH_MONTHLY_LIMIT),
        (f"trip:{trip_id}", settings.TRIPFORGE_SEARCH_MAX_REQUESTS_PER_TRIP),
    ):
        SearchCounter.objects.get_or_create(key=key)
        if not SearchCounter.objects.filter(key=key, used__lt=limit).update(used=F("used") + 1):
            raise SearchUnavailable("Исчерпан лимит Tavily для поездки или текущего месяца.")


def search(trip_id, query, *, domains=(), prefer_domains=False):
    if not settings.TAVILY_API_KEY:
        raise SearchUnavailable("Ключ Tavily не настроен.")
    digest = hashlib.sha256(repr((query, domains, prefer_domains)).encode()).hexdigest()
    key = f"tavily:v4:{trip_id}:{digest}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    if cache.get("tavily:cooldown"):
        raise SearchUnavailable("Tavily временно ограничил запросы.")
    minute = timezone.now().strftime("%Y%m%d%H%M")
    throttle_key = f"tavily:minute:{minute}"
    if not cache.add(throttle_key, 1, 120) and cache.incr(throttle_key) > 30:
        raise SearchUnavailable("Достигнут минутный лимит поисковых запросов.")
    try:
        reserve_credit(trip_id)
    except OperationalError:
        raise SearchUnavailable("Счётчик запросов временно занят. Повторите запуск позже.") from None
    include_content = bool(domains) and not prefer_domains
    payload = {
        "query": query[:380], "search_depth": "basic", "auto_parameters": False, "max_results": 6,
        "include_answer": False, "include_raw_content": "text" if include_content else False,
        "include_published_date": True,
        "language": "ru", "safe_search": True,
    }
    if domains:
        payload["include_domains"] = list(domains)
        payload["include_domains_mode"] = "prefer" if prefer_domains else "restrict"
    try:
        response = fetch_json("POST", ENDPOINT, timeout=7, retries=0, payload=payload,
                              headers={"Authorization": f"Bearer {settings.TAVILY_API_KEY}"})
        rows = response["results"]
        if not isinstance(rows, list):
            raise TypeError
    except ProviderResponseError as error:
        if error.status in (429, 432, 433):
            cache.set("tavily:cooldown", True, 300)
        raise SearchUnavailable("Tavily временно недоступен." if error.status is None
                                else f"Tavily вернул HTTP {error.status}.") from None
    except (KeyError, TypeError):
        raise SearchUnavailable("Не удалось прочитать результаты Tavily.") from None
    retrieved = timezone.now()
    hits = {}
    for row in rows[:6]:
        if not isinstance(row, dict) or not isinstance(row.get("url"), str):
            continue
        try:
            url = public_url(row["url"])
        except ValueError:
            continue
        title = plain_text(row.get("title"), 200)
        snippet = plain_text(row.get("content"), 1800)
        if include_content:
            page = plain_text(row.get("raw_content"), 14000)
            passages = []
            for match in PRICE_MARKER.finditer(page):
                excerpt = page[max(0, match.start() - 150):match.end() + 150].strip()
                if excerpt not in snippet and excerpt not in passages:
                    passages.append(excerpt)
                if len(passages) >= 3:
                    break
            snippet = " [...] ".join(filter(None, (snippet, *passages)))
        published = row.get("published_date")
        if not isinstance(published, str) or not re.fullmatch(r"[0-9T: +Z.-]{10,35}", published):
            published = None
        if title:
            hits[url] = SearchHit(url, title, snippet, retrieved, published)
    result = tuple(hits.values())
    cache.set(key, result, 600)
    return result
