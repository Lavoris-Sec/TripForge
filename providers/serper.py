"""Localized ordinary search results supplied by the Serper API."""

from dataclasses import replace

from django.conf import settings
from django.utils import timezone

from . import billing
from .http import ProviderResponseError
from .tavily import _web_hit


def search(query, *, domains=()):
    if domains:
        query = f"{query[:260]} (" + " OR ".join(f"site:{domain}" for domain in domains) + ")"
    data = billing.request("serper", 1, "POST", "https://google.serper.dev/search", timeout=6,
                           headers={"X-API-KEY": settings.SERPER_API_KEY},
                           payload={"q": query[:380], "gl": "by", "hl": "ru", "num": 6})
    rows = data.get("organic", []) if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ProviderResponseError()
    now = timezone.now()
    hits = []
    for row in rows[:6]:
        if isinstance(row, dict):
            hit = _web_hit({"url": row.get("link"), "title": row.get("title"), "content": row.get("snippet")}, now)
            if hit:
                hits.append(replace(hit, provider="serper"))
    return tuple(hits)
