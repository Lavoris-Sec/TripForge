"""Read a single approved public document already returned by search."""

import re
from dataclasses import replace
from urllib.parse import urlsplit

from django.conf import settings
from django.utils import timezone

from core.models import ProviderState

from . import billing
from .http import ProviderResponseError
from .imports import public_url
from .tavily import _listing_text, plain_text


def allowed(url):
    try:
        checked = urlsplit(public_url(url))
    except ValueError:
        return False
    return checked.scheme == "https" and checked.hostname in settings.TRIPFORGE_FIRECRAWL_DOMAINS


def extract(hit):
    if not allowed(hit.url):
        return None
    response = billing.request(
        "firecrawl", 1, "POST", "https://api.firecrawl.dev/v2/scrape", timeout=12,
        headers={"Authorization": f"Bearer {settings.FIRECRAWL_API_KEY}"},
        payload={"url": hit.url, "formats": ["markdown"], "onlyMainContent": False, "timeout": 8500},
    )
    data = response.get("data") if isinstance(response, dict) and response.get("success") is True else None
    if not isinstance(data, dict):
        raise ProviderResponseError()
    metadata = data.get("metadata")
    downstream = metadata.get("url") if isinstance(metadata, dict) else None
    body = data.get("markdown")
    if not isinstance(downstream, str) or not allowed(downstream) or not isinstance(body, str):
        return None
    if urlsplit(downstream)._replace(fragment="") != urlsplit(hit.url):
        return None
    if metadata.get("statusCode", 200) != 200:
        return None
    cleaned = re.sub(r"(?is)<script\b[^>]*type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
                     r" JSON-LD \1 JSON-LD-END ", body[:120000])
    title = hit.title or plain_text(metadata.get("title"), 200)
    if not title:
        return None
    return replace(hit, title=title, text=f"{_listing_text(cleaned)} [...] {hit.text}",
                   fetched_at=timezone.now(), enrichment="firecrawl")


def refresh_balance():
    response = billing.request(
        "firecrawl", 0, "GET", "https://api.firecrawl.dev/v2/team/credit-usage", timeout=5,
        headers={"Authorization": f"Bearer {settings.FIRECRAWL_API_KEY}"},
    )
    data = response.get("data") if isinstance(response, dict) and response.get("success") is True else None
    remaining = data.get("remainingCredits") if isinstance(data, dict) else None
    if type(remaining) is not int or not 0 <= remaining <= 2_147_483_647:
        raise ProviderResponseError()
    ProviderState.objects.filter(pk="firecrawl").update(remaining=remaining, balance_checked_at=timezone.now())
    return remaining
