"""Forward and reverse geocoding through the documented LocationIQ API."""

import hashlib

from django.conf import settings
from django.core.cache import cache

from . import billing, nominatim
from .address import _address_parts, address_region
from accommodations.engine import haversine_m
from .heigit import validate_coordinate

BASE = "https://us1.locationiq.com/v1"


def _request(endpoint, params):
    digest = hashlib.sha256(repr((endpoint, params)).encode()).hexdigest()
    key = f"locationiq:{digest}"
    saved = cache.get(key)
    if saved is not None:
        return saved
    result = billing.request(
        "locationiq", 1, "GET", f"{BASE}/{endpoint}", timeout=4,
        params={"format": "json", "addressdetails": 1, "normalizeaddress": 1,
                "accept-language": "ru,be", **params, "key": settings.LOCATIONIQ_API_KEY},
    )
    cache.set(key, result, 48 * 3600)
    return result


def _match(row, city, expected, matches_name, *, region):
    name = row.get("name") or row["address"].get("name")
    return nominatim._check({**row, "name": name}, city, expected, matches_name, region=region)


def locate(city, label, *, is_address, matches_name):
    expected = _address_parts(label, city) if is_address else None
    rows = _request("search", {"q": f"{label}, {city}, Беларусь", "countrycodes": "by", "namedetails": 1, "limit": 4})
    points = []
    for row in rows[:4] if isinstance(rows, list) else ():
        try:
            point = _match(row, city, expected, matches_name, region=address_region(label))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        if point:
            points.append(point)
    return nominatim.unique_point(points)


def reverse(point, city, label):
    """Confirm a supplied point against an expected building address."""
    lon, lat = validate_coordinate(point)
    expected = _address_parts(label, city)
    if not all(expected):
        return None
    row = _request("reverse", {"lat": lat, "lon": lon, "zoom": 18})
    try:
        if not (row.get("class") or row.get("category") or row.get("addresstype")):
            # Some reverse responses omit the object type. Require an independent
            # forward building match before using the address from such a response.
            forward = locate(city, label, is_address=True, matches_name=lambda _: False)
            if not forward or haversine_m((lat, lon), forward[::-1]) > 100:
                return None
            row = {**row, "addresstype": "building"}
        point = _match(row, city, expected, lambda _: False, region=address_region(label))
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return nominatim.unique_point([point]) if point and haversine_m((lat, lon), point[::-1]) <= 100 else None
