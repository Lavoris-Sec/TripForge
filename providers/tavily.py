"""Bound and account for requests to the documented Tavily endpoints."""

import hashlib
import re
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from html import unescape
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from django.conf import settings
from django.core.cache import cache
from django.db import OperationalError, transaction
from django.db.models import F
from django.utils import timezone
from django.utils.html import strip_tags

from trips.models import SearchCounter, SearchResponse

from .http import ProviderResponseError, fetch_json
from .imports import public_url

API_ROOT = "https://api.tavily.com"
CREDIT_COST = {"basic": 1, "advanced": 2}
CACHE_TTL = timedelta(minutes=10)
REQUEST_LEASE = timedelta(minutes=2)
MARKDOWN_LINK = re.compile(r"(?<!!)\[([^\[\]\n]{1,160})\]\(([^ )\n]{1,1000})\)")


class SearchUnavailable(Exception):
    def __init__(self, message, *, stop=True):
        super().__init__(message)
        self.stop = stop


@dataclass(frozen=True)
class SearchHit:
    url: str
    title: str
    text: str
    fetched_at: datetime
    published: str | None = None
    linked_listings: tuple = ()


@dataclass
class Usage:
    search_requests: int = 0
    extract_requests: int = 0
    reserved: int = 0
    reported: int = 0
    unreported_requests: int = 0
    reused: int = 0
    max_credits: int = 10


def plain_text(value, limit):
    if not isinstance(value, str):
        return ""
    return " ".join(strip_tags(unescape(value[:limit * 3])).split())[:limit]


def listing_identity(url):
    """Keep the original link for evidence. Ignore marketing parameters for deduplication."""
    parts = urlsplit(url)
    if parts.hostname == "travel.kufar.by" and re.fullmatch(r"/vi/[^/]+/\d+/?", parts.path):
        return f"travel.kufar.by:{parts.path.rstrip('/').rsplit('/', 1)[1]}"
    query = [(key, value) for key, value in parse_qsl(parts.query)
             if not key.casefold().startswith("utm_") and key.casefold() not in {"gclid", "fbclid"}]
    return urlunsplit(("https", parts.hostname or "", parts.path.rstrip("/"), urlencode(sorted(query)), ""))


def _detail_path(host, path):
    return (
        host.endswith(".sutochno.ru") and bool(re.fullmatch(r"/\d{4,}/?", path))
        or host == "travel.kufar.by" and bool(re.fullmatch(r"/vi/[^/]+/\d+/?", path))
    )


def _catalog_links(url, body):
    origin = urlsplit(url)
    if not ((origin.hostname or "").endswith(".sutochno.ru") or origin.hostname == "travel.kufar.by"):
        return ()
    if _detail_path(origin.hostname, origin.path):
        return ()
    listings = {}
    for link in MARKDOWN_LINK.finditer(body[:170000]):
        label = plain_text(link[1], 120)
        if not label or not re.search(r"квартир|студи|апартамент|коттедж|дом|комнат", label, re.I):
            continue
        try:
            target = public_url(urljoin(url, link[2]))
        except ValueError:
            continue
        parts = urlsplit(target)
        if parts.hostname != origin.hostname or not _detail_path(origin.hostname, parts.path):
            continue
        identity = listing_identity(target)
        hint = plain_text(body[link.end():link.end() + 210], 180)
        listings.setdefault(identity, (target, label, hint))
        if len(listings) >= 16:
            break
    return tuple(listings.values())


def _listing_text(body):
    cleaned = re.sub(r"!\[[^\]\n]*\]\([^\n]*?\)", " ", body[:120000])
    cleaned = MARKDOWN_LINK.sub(r"\1", cleaned)
    rates = re.search(r"(?im)^[\t #]*Цены[\t ]*$", cleaned)
    if rates is None:
        return plain_text(cleaned, 16000)
    terms = plain_text(cleaned[rates.end():rates.end() + 4300], 3500)
    overview = plain_text(cleaned[:rates.start()], 10500)
    return f"{terms} [...] {overview}"


@transaction.atomic
def reserve_credit(trip_id, credits=1):
    if credits not in (1, 2):
        raise ValueError("Неподдерживаемая стоимость запроса Tavily.")
    month = timezone.now().strftime("%Y-%m")
    for key, limit in (
        (f"month:{month}", settings.TRIPFORGE_SEARCH_MONTHLY_LIMIT),
        (f"trip:{trip_id}", settings.TRIPFORGE_SEARCH_MAX_REQUESTS_PER_TRIP),
    ):
        SearchCounter.objects.get_or_create(key=key)
        if not SearchCounter.objects.filter(key=key, used__lte=limit - credits).update(used=F("used") + credits):
            raise SearchUnavailable("Исчерпан лимит кредитов Tavily для поездки или текущего месяца.")


@transaction.atomic
def _claim(trip_id, key, credits):
    now = timezone.now()
    row, created = SearchResponse.objects.select_for_update().get_or_create(
        key=key, defaults={"trip_id": trip_id, "expires_at": now + REQUEST_LEASE},
    )
    if not created and row.expires_at > now:
        if row.hits is None:
            raise SearchUnavailable("Этот запрос Tavily уже выполняется.")
        return row.hits
    reserve_credit(trip_id, credits)
    if not created:
        row.hits = None
        row.expires_at = now + REQUEST_LEASE
        row.save(update_fields=["hits", "expires_at"])
    return None


def _request(trip_id, endpoint, payload, parser, *, credits, usage, timeout):
    if not settings.TAVILY_API_KEY:
        raise SearchUnavailable("Ключ Tavily не настроен.")
    key = hashlib.sha256(repr((trip_id, endpoint, payload)).encode()).hexdigest()
    now = timezone.now()
    cached = SearchResponse.objects.filter(pk=key, expires_at__gt=now, hits__isnull=False).first()
    if cached is not None:
        usage.reused += 1
        return _deserialize(cached.hits)
    if usage.reserved + credits > usage.max_credits:
        raise SearchUnavailable("Достигнут предел кредитов для выбранного режима.", stop=False)
    if cache.get("tavily:cooldown"):
        raise SearchUnavailable("Tavily временно ограничил запросы.")
    throttle_key = f"tavily:minute:{now:%Y%m%d%H%M}"
    if not cache.add(throttle_key, 1, 120) and cache.incr(throttle_key) > 30:
        raise SearchUnavailable("Достигнут минутный лимит поисковых запросов.")
    try:
        stored = _claim(trip_id, key, credits)
    except OperationalError:
        raise SearchUnavailable("Счётчик запросов временно занят. Повторите запуск позже.") from None
    if stored is not None:
        usage.reused += 1
        return _deserialize(stored)
    if endpoint == "search":
        usage.search_requests += 1
    else:
        usage.extract_requests += 1
    usage.reserved += credits
    reported = None
    try:
        response = fetch_json("POST", f"{API_ROOT}/{endpoint}", timeout=timeout, retries=0, payload=payload,
                              headers={"Authorization": f"Bearer {settings.TAVILY_API_KEY}"})
        if isinstance(response, dict) and isinstance(response.get("usage"), dict):
            reported = response["usage"].get("credits")
        rows = response["results"]
        if not isinstance(rows, list):
            raise TypeError
        result = parser(rows, timezone.now())
    except ProviderResponseError as error:
        if error.status in (429, 432, 433, 434):
            cache.set("tavily:cooldown", True, 300)
        message = "Tavily временно недоступен." if error.status is None else f"Tavily вернул HTTP {error.status}."
        raise SearchUnavailable(message, stop=error.status is not None and error.status < 500) from None
    except (KeyError, TypeError):
        raise SearchUnavailable("Не удалось прочитать результаты Tavily.", stop=False) from None
    finally:
        if type(reported) is int and reported >= 0:
            usage.reported += reported
        else:
            usage.unreported_requests += 1
    SearchResponse.objects.filter(pk=key).update(
        hits=[{**asdict(hit), "fetched_at": hit.fetched_at.isoformat()} for hit in result],
        expires_at=timezone.now() + CACHE_TTL,
    )
    return result


def _deserialize(rows):
    return tuple(SearchHit(**{**row, "fetched_at": datetime.fromisoformat(row["fetched_at"])}) for row in rows)


def _web_hit(row, retrieved):
    if not isinstance(row, dict) or not isinstance(row.get("url"), str):
        return None
    try:
        url = public_url(row["url"])
    except ValueError:
        return None
    published = row.get("published_date")
    if not isinstance(published, str) or not re.fullmatch(r"[0-9T: +Z.-]{10,35}", published):
        published = None
    title = plain_text(row.get("title"), 200)
    if title:
        return SearchHit(url, title, plain_text(row.get("content"), 2800), retrieved, published)


def search(trip_id, query, *, domains=(), prefer_domains=False, depth="basic", max_results=10, country=None, usage=None):
    max_results = min(max_results, 12)
    payload = {
        "query": query[:380], "search_depth": depth, "auto_parameters": False, "max_results": max_results,
        "include_answer": False, "include_raw_content": False, "include_published_date": True,
        "include_usage": True, "language": "ru", "safe_search": True,
    }
    if country:
        payload["country"] = country
    if domains:
        payload.update(include_domains=list(domains), include_domains_mode="prefer" if prefer_domains else "restrict")

    def parse(rows, retrieved):
        hits = (_web_hit(row, retrieved) for row in rows[:max_results])
        return tuple(hit for hit in hits if hit)

    return _request(trip_id, "search", payload, parse, credits=CREDIT_COST[depth],
                    usage=usage or Usage(), timeout=12)


def extract(trip_id, hits, *, usage=None):
    """Request up to five URLs already returned by Search. Reserve the entire Basic batch."""
    originals = {public_url(hit.url): hit for hit in hits[:5]}
    if not originals:
        return ()
    payload = {
        "urls": sorted(originals), "extract_depth": "basic", "format": "markdown",
        "include_usage": True, "include_published_date": True, "timeout": 12,
    }

    def parse(rows, retrieved):
        extracted = []
        for row in rows[:5]:
            if not isinstance(row, dict) or not isinstance(row.get("url"), str):
                continue
            try:
                url = public_url(row["url"])
            except ValueError:
                continue
            hit = originals.get(url)
            body = row.get("raw_content")
            if hit is not None and isinstance(body, str) and body.strip():
                links = _catalog_links(hit.url, body)
                # Preserve explicit JSON-LD script blocks if Tavily includes them.
                body = re.sub(r'(?is)<script\b[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
                              r" JSON-LD \1 JSON-LD-END ", body[:120000])
                head = _listing_text(body)
                extracted.append(replace(hit, text=f"{head} [...] {hit.text}", fetched_at=retrieved,
                                         linked_listings=links))
        return tuple(extracted)

    return _request(trip_id, "extract", payload, parse, credits=CREDIT_COST["basic"],
                    usage=usage or Usage(), timeout=15)
