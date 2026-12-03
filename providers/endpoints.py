"""Verify an address or named destination separately from its search city."""

import re
import unicodedata

from django.conf import settings

from accommodations.engine import haversine_m

from .address import (
    _address_parts, _catalog_aliases, _city_bounds, _city_matches, _photon_features, _same_address, photon_address,
)
from .cities import city_point
from .heigit import RoutingUnavailable, geocode, validate_coordinate
from .overpass import _elements

_STREET = re.compile(r"\b(?:ул(?:ица|\.)|вул(?:іца|\.)|проспект|праспект|пр-т|пер(?:еулок|\.)|завулак|площадь|плошча)\b", re.I)
_INSTITUTION = {"гимназия", "школа", "лицей", "каледж", "колледж"}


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
    """Verify a mapped venue by its complete name and its explicit city tag."""
    instance = settings.TRIPFORGE_ADDRESS_OVERPASS_INSTANCE
    if not city_point(city) or not instance:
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
    query = "[out:json][timeout:5];(" + "".join(
        f'nwr["{key}"~"{pattern}",i]["addr:city"][!highway]{bbox};' for key in ("name", "name:ru", "name:be")
    ) + ");out center 30;"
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
            if not _city_matches(city, tags["addr:city"]) or not any(
                _matches_name(label, tags.get(key, "")) for key in ("name", "name:ru", "name:be")
            ):
                continue
            geometry = row.get("center", row)
            points.append(validate_coordinate([geometry["lon"], geometry["lat"]]))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return points


def exact_endpoint(city, label, locate=geocode):
    """Return coordinates only when the provider identifies the requested point."""
    if not city or not label:
        return None
    words = _words(label)
    if not words:
        return None
    house, street = _address_parts(label, city)
    is_address = bool(house and street and words[0] not in _INSTITUTION
                      and (_STREET.search(label) or not re.search(r"№|\b(?:вокзал|отель|музей)\b", label, re.I)))
    try:
        match = locate(f"{label}, {city}", **({"address_only": True} if is_address else {}))
    except RoutingUnavailable:
        match = None
    if match:
        found = match.get("label", "")
        parts = found.split(",")
        if (_same_address(house, street, found, city) if is_address else
                _matches_name(label, parts[0]) and any(_city_matches(city, part.strip()) for part in parts[1:])):
            return [match["longitude"], match["latitude"]], "HeiGIT"
    if not settings.TRIPFORGE_PHOTON_ENABLED:
        return None
    if is_address:
        _catalog_aliases(city, [frozenset(street)])
        match = photon_address(label, city)
        if match:
            return [match[1], match[0]], "Photon / OpenStreetMap"
        return None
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
    source = "Photon / OpenStreetMap"
    if not points:
        points = _named_osm(city, label, words)
        source = "OpenStreetMap / Overpass"
    if points and all(haversine_m(points[0][::-1], point[::-1]) <= 100 for point in points):
        lon, lat = points[0]
        return [round(lon, 6), round(lat, 6)], source
    return None
