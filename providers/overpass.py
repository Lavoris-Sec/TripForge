"""Fetch a limited set of public nearby sights via the documented Overpass API."""

import json
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from django.conf import settings
from django.core.cache import cache

from .heigit import MAX_RESPONSE_BYTES, NoRedirect, RoutingUnavailable, validate_coordinate

ENDPOINT = "https://overpass-api.de/api/interpreter"


def nearby_sights(longitude, latitude):
    if not settings.TRIPFORGE_OVERPASS_ENABLED:
        raise RoutingUnavailable("Поиск по OpenStreetMap отключён.")
    longitude, latitude = validate_coordinate((longitude, latitude))
    key = f"overpass:sights:{latitude:.4f}:{longitude:.4f}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    # One request per minute per app process keeps interactive use within a small budget.
    if not cache.add("overpass:sights:cooldown", 1, timeout=60):
        raise RoutingUnavailable("Повторите поиск OpenStreetMap через минуту.")
    query = (
        f'[out:json][timeout:8];nwr(around:3000,{latitude:.4f},{longitude:.4f})'
        '["tourism"~"^(attraction|museum|gallery|viewpoint|artwork)$"]["name"];out center 30;'
    )
    request = Request(ENDPOINT, data=urlencode({"data": query}).encode("ascii"), headers={
        "User-Agent": "TripForge/2.0", "Content-Type": "application/x-www-form-urlencoded",
    })
    try:
        with build_opener(NoRedirect()).open(request, timeout=10) as response:
            data = response.read(MAX_RESPONSE_BYTES + 1)
        if len(data) > MAX_RESPONSE_BYTES:
            raise ValueError
        elements = json.loads(data)["elements"]
        if not isinstance(elements, list):
            raise ValueError
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        raise RoutingUnavailable("OpenStreetMap временно не вернул достопримечательности.") from None

    sights = []
    for entry in elements[:30]:
        try:
            kind, identifier = entry["type"], entry["id"]
            if kind not in {"node", "way", "relation"} or type(identifier) is not int or identifier <= 0:
                continue
            point = entry.get("center", entry)
            lon, lat = validate_coordinate((point["lon"], point["lat"]))
            name = entry["tags"].get("name:ru") or entry["tags"]["name"]
            if not isinstance(name, str) or not name.strip():
                continue
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        sights.append({
            "external_id": f"{kind}/{identifier}", "name": name[:120],
            "longitude": round(lon, 6), "latitude": round(lat, 6),
            "category": str(entry["tags"].get("tourism", ""))[:60],
            "source_url": f"https://www.openstreetmap.org/{kind}/{identifier}",
        })
    cache.set(key, sights, timeout=3600)
    return sights
