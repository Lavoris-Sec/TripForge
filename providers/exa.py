"""Semantic search with bounded, verbatim highlights for evidence validation."""

from dataclasses import replace

from django.conf import settings
from django.utils import timezone

from . import billing
from .http import ProviderResponseError
from .tavily import _web_hit


def search(query, *, domains=()):
    body = {"query": query[:380], "type": "fast" if domains else "lite", "numResults": 6,
            "contents": {"highlights": {"maxCharacters": 900}}}
    if domains:
        body["includeDomains"] = list(domains)
    data = billing.request("exa", 7 if domains else 4, "POST", "https://api.exa.ai/search",
                           timeout=7, headers={"x-api-key": settings.EXA_API_KEY}, payload=body)
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ProviderResponseError()
    now = timezone.now()
    hits = []
    for row in rows[:6]:
        if not isinstance(row, dict):
            continue
        highlights = row.get("highlights")
        quote = " […] ".join(value[:1000] for value in highlights[:6] if isinstance(value, str)) if isinstance(highlights, list) else ""
        hit = _web_hit({**row, "content": quote, "published_date": row.get("publishedDate")}, now)
        if hit:
            hits.append(replace(hit, provider="exa"))
    return tuple(hits)
