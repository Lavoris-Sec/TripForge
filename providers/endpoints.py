"""Verify an address or named destination separately from its search city."""

import json
import re
import unicodedata
from urllib.parse import urlsplit

from django.conf import settings

from accommodations.engine import haversine_m

from .address import (
    _address_parts, _catalog_aliases, _city_bounds, _city_matches, _photon_features, _same_address, photon_address,
)
from .cities import city_point, split_endpoint
from .fallback import FallbackManager
from .heigit import RoutingUnavailable, geocode, validate_coordinate
from . import billing, evidence, exa, geoapify, locationiq, nominatim, serper
from .overpass import _elements

_STREET = re.compile(r"\b(?:ул(?:ица|\.)|вул(?:іца|\.)|проспект|праспект|пр-т|пер(?:еулок|\.)|завулак|площадь|плошча)\b", re.I)
_INSTITUTION = {"гимназия", "школа", "лицей", "каледж", "колледж"}
_OFFICIAL_DOMAINS = ("edu.by", "gov.by")


def _words(text):
    normalized = unicodedata.normalize("NFKC", text.replace("№", " ")).casefold().translate(str.maketrans("іёў", "иеу"))
    return [word for word in re.findall(r"[^\W\d]+|\d+", normalized) if word not in {"гуо", "дзуа"}]


def _matches_name(expected, actual):
    wanted, found = _words(expected), _words(actual)
    if not wanted:
        return False
    if wanted == found:
        return True
    return (len(wanted) == 2 and wanted[0] in _INSTITUTION and wanted[1].isdigit()
            and found[:2] == wanted and (len(found) == 2 or not found[2].isdigit()))


def _named_osm(city, label, words):
    """Verify a mapped venue inside the administrative area of its search city."""
    instance = settings.TRIPFORGE_ADDRESS_OVERPASS_INSTANCE
    center = city_point(city)
    if not center or not instance:
        return []
    west, south, east, north = _city_bounds(city)
    bbox = f"({south:.5f},{west:.5f},{north:.5f},{east:.5f})"
    if len(words) == 2 and words[0] in _INSTITUTION and words[1].isdigit():
        token = re.escape(words[0]).replace("и", "[иі]")
        pattern = rf"{token}[[:space:]]*(№[[:space:]]*)?{words[1]}([^[:digit:]]|$)"
    else:
        token = max((word for word in words if word.isalpha()), key=len, default="")
        if len(token) < 4:
            return []
        pattern = re.escape(token).replace("и", "[иі]")
    city_value = json.dumps(city, ensure_ascii=False)
    areas = "".join(f'area.containing["boundary"="administrative"]["{key}"={city_value}];'
                    for key in ("name", "name:ru", "name:be"))
    selectors = "".join(f'nwr(area.city)["{key}"~"{pattern}",i][!highway]{bbox};'
                        for key in ("name", "name:ru", "name:be"))
    # Also accept an explicit city tag if a small settlement has no administrative polygon.
    explicit = "".join(f'nwr["{key}"~"{pattern}",i]["addr:city"][!highway]{bbox};'
                       for key in ("name", "name:ru", "name:be"))
    lon, lat = center
    query = f"[out:json][timeout:5];is_in({lat},{lon})->.containing;({areas})->.city;({selectors}{explicit});out center 30;"
    try:
        rows, _ = _elements(query, instance=instance, cooldown=3)
    except RoutingUnavailable:
        return []
    if len(rows) >= 30:
        return []
    points = []
    for row in rows:
        try:
            tags = row["tags"]
            locality = tags.get("addr:city")
            # Only the administrative-area branch can return objects without an explicit city.
            if (locality and not _city_matches(city, locality)) or not any(
                _matches_name(label, tags.get(key, "")) for key in ("name", "name:ru", "name:be")
            ):
                continue
            geometry = row.get("center", row)
            points.append(validate_coordinate([geometry["lon"], geometry["lat"]]))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return points


def _named_photon(city, label, words):
    center = city_point(city)
    params = {"q": f"{' '.join(words) if words[0] in _INSTITUTION else label}, {city}", "countrycode": "BY", "limit": 8}
    if center:
        params.update(lon=center[0], lat=center[1], bbox=",".join(map(str, _city_bounds(city))))
    points = []
    for feature in _photon_features(params) or ():
        props = feature["properties"]
        if (props.get("countrycode") != "BY" or not _city_matches(city, props.get("city") or "")
                or not _matches_name(label, str(props.get("name") or ""))):
            continue
        try:
            if feature["geometry"]["type"] == "Point":
                points.append(validate_coordinate(feature["geometry"]["coordinates"]))
        except (KeyError, TypeError, ValueError):
            continue
    return points


def _unique_point(points):
    if points and all(haversine_m(points[0][::-1], point[::-1]) <= 100 for point in points):
        lon, lat = points[0]
        return [round(lon, 6), round(lat, 6)]
    return None


def _official_address(city, label, search):
    results = search(f"{city} {label} официальный адрес улица и номер дома", domains=_OFFICIAL_DOMAINS)
    addresses = {}
    for hit in results:
        host = urlsplit(hit.url).hostname or ""
        if (not any(host == domain or host.endswith("." + domain) for domain in _OFFICIAL_DOMAINS)
                or not _matches_name(label, hit.title)
                or not evidence.location_matches(city, f"{hit.title} {hit.text}")):
            continue
        match = evidence.ADDRESS.search(hit.text) or evidence.ADDRESS_SUFFIX.search(hit.text)
        if match:
            end = evidence.ADDRESS_DETAIL.match(hit.text, match.end()).end()
            candidate = hit.text[match.start():end].rstrip(".,")
            house, street = _address_parts(candidate, city)
            if house and street:
                addresses[(house, frozenset(street))] = candidate
    return next(iter(addresses.values())) if len(addresses) == 1 else None


def exact_endpoint(city, label, locate=geocode):
    """Resolve a single user-selected endpoint; city centres never fill missing points."""
    hinted_city, endpoint = split_endpoint(label or "")
    if hinted_city and endpoint and _city_matches(city, hinted_city):
        label = endpoint
    words = _words(label or "")
    if not city or not words:
        return None
    house, street = _address_parts(label, city)
    is_address = bool(house and street and words[0] not in _INSTITUTION
                      and (_STREET.search(label) or not re.search(r"№|\b(?:вокзал|отель|музей)\b", label, re.I)))
    fallback = FallbackManager(attempts=9, seconds=27)

    def heigit_point():
        match = locate(f"{label}, {city}", **({"address_only": True} if is_address else {}))
        if not isinstance(match, dict):
            return None
        found = match.get("label", "")
        parts = found.split(",")
        if (_same_address(house, street, found, city) if is_address else
                _matches_name(label, parts[0]) and any(_city_matches(city, part.strip()) for part in parts[1:])):
            return [match["longitude"], match["latitude"]]
        return None

    def photon_point():
        if is_address:
            _catalog_aliases(city, [frozenset(street)])
            match = photon_address(label, city)
            return [match[1], match[0]] if match else None
        return _unique_point(_named_photon(city, label, words))

    point = fallback.attempt("point", "HeiGIT", heigit_point, errors=(RoutingUnavailable,))
    if point:
        return point, "HeiGIT"
    for key, adapter, source in (
        ("geoapify", geoapify, geoapify.ATTRIBUTION),
        ("locationiq", locationiq, "LocationIQ / OpenStreetMap"),
    ):
        if billing.enabled(key):
            point = fallback.attempt("point", key, lambda: adapter.locate(
                city, label, is_address=is_address, matches_name=lambda name: _matches_name(label, name),
            ))
            if point:
                return point, source
    if settings.TRIPFORGE_PHOTON_ENABLED:
        point = fallback.attempt("point", "Photon", photon_point)
        if point:
            return point, "Photon / OpenStreetMap"
    if not is_address and (settings.TRIPFORGE_PHOTON_ENABLED or settings.TRIPFORGE_OVERPASS_ENABLED):
        point = fallback.attempt("point", "Overpass", lambda: _unique_point(_named_osm(city, label, words)))
        if point:
            return point, "OpenStreetMap / Overpass"
    if nominatim.enabled():
        point = fallback.attempt("point", "Nominatim", lambda: nominatim.locate(
            city, label, is_address=is_address, matches_name=lambda name: _matches_name(label, name),
        ))
        if point:
            return point, "Nominatim / OpenStreetMap"
    if not is_address and words[0] in _INSTITUTION and billing.enabled("geoapify"):
        for key, search in (("exa", exa.search), ("serper", serper.search)):
            if billing.enabled(key):
                address = fallback.attempt("official_address", key, lambda: _official_address(city, label, search))
                if address:
                    point = fallback.attempt("official_building", "geoapify", lambda: geoapify.locate(
                        city, address, is_address=True, matches_name=lambda _: False,
                    ))
                    if point:
                        return point, geoapify.ATTRIBUTION
    return None
