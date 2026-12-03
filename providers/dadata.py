"""Use address suggestions only in response to a form search or explicit selection."""

import hashlib
import re
from itertools import islice

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.db import OperationalError
from django.db.models import F
from django.utils import timezone

from trips.models import SearchCounter

from . import geoapify
from .address import _address_parts, _city_matches
from .cities import split_endpoint
from .heigit import validate_coordinate
from .http import ProviderResponseError, fetch_json

API_URL = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/suggest/address"
SELECTION_SALT = "tripforge.dadata.suggestion"
POINT_SALT = "tripforge.dadata.point"
MAX_AGE = 20 * 60
# Addresses of apartments and people are outside the scope of trip suggestions.
PRIVATE_UNIT = re.compile(r"(?:[,\s]+(?:кв(?:артира)?|кватэра|офис|пад'езд|подъезд)\.?\s*\d.*)$", re.I)


def _read(token, salt, user_id):
    try:
        value = signing.loads(token, salt=salt, max_age=MAX_AGE)
        if isinstance(value, dict) and value.get("user") == user_id:
            return value
    except signing.BadSignature:
        pass
    return None


def _row(item, city):
    data = item.get("data") or {}
    if data.get("country_iso_code") != "BY" and not (
        not data.get("country_iso_code") and data.get("country") in {"Беларусь", "Белоруссия"}
    ):
        return None
    value = item.get("unrestricted_value")
    if not isinstance(value, str) or not 1 <= len(value) <= 200 or PRIVATE_UNIT.search(value):
        return None
    found = data.get("city") or data.get("settlement") or split_endpoint(value)[0]
    if not isinstance(found, str) or not found or len(found) > 100 or city and not _city_matches(city, found):
        return None
    found = city or split_endpoint(found)[0]
    point = ""
    parts = value.split(",")
    for i, part in enumerate(parts):
        candidate = re.sub(r"^(?:г\.?|город|горад)\s+", "", part.strip(), flags=re.I)
        if _city_matches(found, candidate):
            point = ", ".join(part.strip() for part in parts[i+1:])
            break
    if not point:
        _, point = split_endpoint(value)
    return found, point, value, data


def _request(query, city, count, user_id, *, cities_only=False):
    if not settings.DADATA_API_KEY or not settings.TRIPFORGE_DADATA_DAILY_LIMIT:
        return ()
    payload = {"query": PRIVATE_UNIT.sub("", query).strip(), "count": count, "locations": [{"country": "*"}]}
    if city:
        # Foreign hierarchies may omit FIAS fields; bias then strictly filter the returned city.
        payload["query"] = f"{city}, {payload['query']}" if count != 1 else payload["query"]
        payload["locations_boost"] = [{"country": "Беларусь", "city": city}]
    if cities_only:
        payload.update(from_bound={"value": "city"}, to_bound={"value": "settlement"})
    key = "dadata:" + hashlib.sha256(repr(payload).encode()).hexdigest()
    saved = cache.get(key)
    if saved is not None:
        return saved
    if not cache.add(f"dadata:user:{user_id}", 1, 60) and cache.incr(f"dadata:user:{user_id}") > 15:
        return ()
    try:
        day = f"dadata:day:{timezone.now():%Y-%m-%d}"
        SearchCounter.objects.get_or_create(key=day)
        if not SearchCounter.objects.filter(pk=day, used__lt=settings.TRIPFORGE_DADATA_DAILY_LIMIT).update(used=F("used") + 1):
            return ()
        response = fetch_json("POST", API_URL, payload=payload, timeout=4, retries=0,
                              headers={"Authorization": f"Token {settings.DADATA_API_KEY}"})
    except (OperationalError, ProviderResponseError):
        return ()
    rows = response.get("suggestions") if isinstance(response, dict) else None
    result = []
    for row in islice(rows, count) if isinstance(rows, list) else ():
        try:
            parsed = _row(row, city)
        except (AttributeError, TypeError, ValueError):
            continue
        if parsed and (not city or parsed[1]):
            found, point, value, data = parsed
            result.append((found, point, value, data.get("qc_geo"), data.get("geo_lon"), data.get("geo_lat")))
    cache.set(key, result, 90)
    return result


def suggestions(query, city, user_id):
    result = [
        {"label": value, "value": point if city else found,
         "selection": signing.dumps({"user": user_id, "city": found, "point": point, "value": value}, salt=SELECTION_SALT)
         if city else ""}
        for found, point, value, _, _, _ in _request(query, city, 5, user_id, cities_only=not city)
    ]
    if result or not settings.GEOAPIFY_API_KEY or not cache.add(f"geoapify:suggest:{user_id}", 1, 2):
        return result
    query = PRIVATE_UNIT.sub("", query).strip()
    if len(query) < 3 or PRIVATE_UNIT.search(city):
        return []
    try:
        rows = geoapify.suggestions(query, city)
    except ProviderResponseError:
        return []
    return [
        {"label": value + " · Geoapify / OpenStreetMap", "value": point if city else found,
         "selection": signing.dumps({"user": user_id, "city": found, "point": point, "geoapify": coords},
                                    salt=SELECTION_SALT) if coords else ""}
        for found, point, value, coords in rows
    ]


def confirm(token, user_id):
    selected = _read(token, SELECTION_SALT, user_id)
    if not selected:
        return None
    city, point = selected["city"], selected["point"]
    house, street = _address_parts(point, city)
    if not house or not street:
        return None
    if selected.get("geoapify"):
        return signing.dumps({"user": user_id, "city": city, "point": point, "coords": selected["geoapify"],
                              "source": "geoapify"}, salt=POINT_SALT)
    for _, candidate, full, quality, lon, lat in _request(selected["value"], city, 1, user_id):
        if full != selected["value"] or candidate != point or str(quality) != "0":
            continue
        try:
            longitude, latitude = validate_coordinate([float(lon), float(lat)])
        except (TypeError, ValueError):
            continue
        if 23 <= longitude <= 33 and 51 <= latitude <= 57:
            return signing.dumps({"user": user_id, "city": city, "point": point,
                                  "coords": [round(longitude, 6), round(latitude, 6)], "source": "dadata"}, salt=POINT_SALT)
    return None


def selected_point(token, user_id, city, point, *, with_source=False):
    selected = _read(token, POINT_SALT, user_id)
    if not selected or selected["city"] != city or selected["point"] != point:
        return None
    if with_source:
        source = geoapify.ATTRIBUTION if selected.get("source") == "geoapify" else "DaData"
        return selected["coords"], source
    return selected["coords"]
