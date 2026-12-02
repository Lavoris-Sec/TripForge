"""Use fixed HeiGIT endpoints and keep API keys in request headers."""

import hashlib
import json
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings
from django.core.cache import cache

API_ROOT = "https://api.heigit.org"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class RoutingUnavailable(Exception):
    """A provider is disabled, unavailable or returned an unusable result."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


def _request_data(path, *, query=None, payload=None):
    if not settings.HEIGIT_API_KEY:
        raise RoutingUnavailable("Геосервисы отключены. Ключ HeiGIT не настроен.")
    url = API_ROOT + path
    if query:
        url += "?" + urlencode(query)
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request(url, data=body, headers={
        "Authorization": settings.HEIGIT_API_KEY, "Accept": "application/json, application/geo+json",
        "Content-Type": "application/json", "User-Agent": "TripForge/2.0",
    })
    try:
        with build_opener(_NoRedirect()).open(request, timeout=4) as response:
            data = response.read(MAX_RESPONSE_BYTES + 1)
        if len(data) > MAX_RESPONSE_BYTES:
            raise ValueError
        return json.loads(data)
    except (OSError, URLError, ValueError, RecursionError):
        raise RoutingUnavailable("Геосервис временно недоступен.") from None


def validate_coordinate(coordinate):
    lon, lat = coordinate
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in (lon, lat)):
        raise ValueError
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise ValueError
    return lon, lat


def geocode(text):
    normalized = " ".join(text.split())
    digest = hashlib.sha256(normalized.casefold().encode("utf-8")).hexdigest()
    key = f"heigit:geocode:by:{digest}"
    if not settings.HEIGIT_API_KEY:
        raise RoutingUnavailable("Геокодирование отключено. Ключ HeiGIT не настроен.")
    cached = cache.get(key)
    if cached is not None:
        return cached
    data = _request_data("/pelias/v1/search", query={"text": normalized, "boundary.country": "BY", "size": 1})
    try:
        feature = data["features"][0]
        if feature["geometry"]["type"] != "Point" or feature["properties"]["country_a"] != "BLR":
            raise ValueError
        lon, lat = validate_coordinate(feature["geometry"]["coordinates"])
        label = feature["properties"]["label"]
        if not isinstance(label, str):
            raise ValueError
        match = {"longitude": round(lon, 6), "latitude": round(lat, 6), "label": label[:200]}
    except (IndexError, KeyError, TypeError, ValueError):
        raise RoutingUnavailable("Геосервис не вернул подходящего адреса в Беларуси.") from None
    cache.set(key, match, timeout=600)
    return match
