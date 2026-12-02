"""Transient links from the documented Brave Web Search endpoint."""

from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache

from .http import ProviderResponseError, fetch_json
from .imports import public_url
from .search import ProviderUnavailable

DOMAINS = ("kufar.by", "realt.by", "nochy.by", "dayrent.by", "rentatut.by")


def discover_links(criteria):
    if not settings.BRAVE_SEARCH_API_KEY:
        raise ProviderUnavailable("Brave Search отключён. Ключ не настроен.")
    if not cache.add("brave:cooldown", 1, timeout=30):
        raise ProviderUnavailable("Повторите поиск Brave через 30 секунд.")
    nights = (criteria.check_out - criteria.check_in).days
    query = f"{criteria.city} Беларусь жильё посуточно {criteria.guests} гостей {nights} ночи"
    query += " (" + " OR ".join(f"site:{domain}" for domain in DOMAINS) + ")"
    try:
        data = fetch_json("GET", "https://api.search.brave.com/res/v1/web/search", timeout=5,
                          params={"q": query, "count": 10, "search_lang": "ru"},
                          headers={"X-Subscription-Token": settings.BRAVE_SEARCH_API_KEY})
    except ProviderResponseError as error:
        if error.status == 429:
            cache.set("brave:cooldown", 1, timeout=600)
        status = f"HTTP {error.status}" if error.status else "HTTP-ответ отсутствует"
        raise ProviderUnavailable(f"Brave Search недоступен. {status}.") from None
    if not isinstance(data, dict):
        raise ProviderUnavailable("Brave Search вернул неполный ответ.")
    web = data.get("web")
    if web is None:
        return []
    if not isinstance(web, dict) or not isinstance(web.get("results"), list):
        raise ProviderUnavailable("Brave Search вернул неполный ответ.")
    results = {}
    for row in web["results"][:10]:
        try:
            if not isinstance(row["url"], str) or not isinstance(row["title"], str):
                continue
            url = public_url(row["url"])
            host = urlsplit(url).hostname
            if any(host == domain or host.endswith("." + domain) for domain in DOMAINS):
                results.setdefault(url, row["title"][:200])
        except (KeyError, TypeError, ValueError):
            continue
    return list(results.items())
