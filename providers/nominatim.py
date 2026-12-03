"""A bounded point lookup against an operator-authorized Nominatim server."""

import hashlib
from datetime import timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache
from django.db import OperationalError
from django.utils import timezone

from accommodations.engine import haversine_m
from core.models import ProviderGate

from .address import HOUSE_NUMBER, _address_parts, _city_matches, _number, _region_matches, address_region, street_matches
from .heigit import validate_coordinate
from .http import ProviderResponseError, fetch_json

TIMEOUT = 4
NAME_CATEGORIES = {"amenity", "tourism", "historic", "railway", "leisure", "shop", "office"}


def _url():
    if not settings.NOMINATIM_ENABLED or not settings.NOMINATIM_USER_AGENT:
        return None
    try:
        url = urlsplit(settings.NOMINATIM_BASE_URL)
        host = (url.hostname or "").rstrip(".")
        # OSMF's public demo is deliberately excluded. Only an authorized instance may be configured.
        if (not host or host == "openstreetmap.org" or host.endswith(".openstreetmap.org")
                or url.username or url.password or url.query or url.fragment):
            return None
        if url.scheme != "https" and not (url.scheme == "http" and host in {"127.0.0.1", "localhost", "::1"}):
            return None
        return settings.NOMINATIM_BASE_URL.rstrip("/") + "/search"
    except ValueError:
        return None


def enabled():
    return bool(_url())


def _claim():
    now = timezone.now()
    lease = now + timedelta(seconds=2 * TIMEOUT + 2)
    ProviderGate.objects.get_or_create(key="nominatim", defaults={"next_allowed_at": now})
    if ProviderGate.objects.filter(key="nominatim", next_allowed_at__lte=now).update(next_allowed_at=lease):
        return lease
    return None


def _check(row, city, expected_address, matches_name, *, region=""):
    address = row["address"]
    locality = next((address[key] for key in ("city", "town", "village", "municipality", "hamlet")
                     if isinstance(address.get(key), str)), "")
    if (address.get("country_code") != "by" or not _city_matches(city, locality)
            or region and not _region_matches(region, address.get("state", ""))):
        return None
    if expected_address:
        number, street = expected_address
        actual = HOUSE_NUMBER.fullmatch(str(address.get("house_number", "")))
        category = row.get("class") or row.get("category")
        if (not actual or _number(actual) != number or not street_matches(street, address.get("road", ""), city)
                or row.get("addresstype") not in {"house", "building"} and category != "building"):
            return None
    else:
        names = row.get("namedetails") or {}
        if ((row.get("class") or row.get("category")) not in NAME_CATEGORIES
                or not any(matches_name(name) for name in (row.get("name"), names.get("name:ru"), names.get("name:be"))
                           if isinstance(name, str))):
            return None
    lon, lat = validate_coordinate([float(row["lon"]), float(row["lat"])])
    return (lon, lat) if 23 <= lon <= 33 and 51 <= lat <= 57 else None


def locate(city, label, *, is_address, matches_name):
    url = _url()
    if not url or not city or not label or len(label) > 200:
        return None
    expected = _address_parts(label, city) if is_address else None
    if expected is not None and not all(expected):
        return None
    digest = hashlib.sha256(repr((url, city.casefold(), label.casefold(), is_address)).encode()).hexdigest()
    key = f"nominatim:v1:{digest}"
    saved = cache.get(key)
    if saved is not None:
        return saved or None
    try:
        lease = _claim()
    except OperationalError:
        return None
    if lease is None:
        return None
    delay = 1.1
    try:
        rows = fetch_json("GET", url, timeout=TIMEOUT, retries=0, headers={"User-Agent": settings.NOMINATIM_USER_AGENT},
                          params={"q": f"{label}, {city}", "countrycodes": "by", "format": "jsonv2",
                                  "addressdetails": 1, "namedetails": 1, "accept-language": "ru,be", "limit": 4})
    except ProviderResponseError as error:
        if error.status in (403, 429):
            delay = max(60, error.retry_after or 0)
        return None
    finally:
        try:
            ProviderGate.objects.filter(key="nominatim", next_allowed_at=lease).update(
                next_allowed_at=timezone.now() + timedelta(seconds=delay),
            )
        except OperationalError:
            # The original lease stays active when the database cannot update it.
            pass
    points = []
    for row in rows[:4] if isinstance(rows, list) else ():
        try:
            match = _check(row, city, expected, matches_name, region=address_region(label))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        if match:
            points.append(match)
    result = unique_point(points)
    if result:
        cache.set(key, result, 86400)
        return result
    cache.set(key, False, 1800)
    return None


def unique_point(points):
    """Return one verified match only when returned coordinates agree."""
    if points and all(haversine_m(points[0][::-1], other[::-1]) <= 100 for other in points):
        return [round(value, 6) for value in points[0]]
    return None
