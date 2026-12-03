"""Resolve the building of a listing. City centres are never address results."""

import hashlib
import re
from dataclasses import replace
from decimal import Decimal
from time import monotonic, sleep

from django.conf import settings
from django.core.cache import cache

from accommodations.engine import haversine_m

from .cities import city_point
from .heigit import RoutingUnavailable, geocode, validate_coordinate
from .http import ProviderResponseError, fetch_json
from .fallback import FallbackManager
from .overpass import _elements

PHOTON_URL = "https://photon.komoot.io/api/"
REGION = re.compile(r"\b(?:обл(?:асть)?|вобл(?:асць)?)\b", re.I)
UNIT = re.compile(r"[,\s]+(?:кв(?:артира)?|кватэра)\.?\s*\d+[а-яa-z]?\s*$", re.I)
ADDRESS_TYPES = {
    "ул", "улица", "вулица", "вул", "проспект", "праспект", "пр", "просп", "прт",
    "переулок", "завулак", "пер", "зав", "дом", "д", "будынак", "буд", "корп", "корпус", "к", "г",
}
HOUSE_NUMBER = re.compile(
    r"(?<!\w)(\d{1,4})([а-яa-z])?(?:\s*([/-])\s*(\d{1,3}[а-яa-z]?)"
    r"|[\s,]*(?:корпус|корп\.?|[кk]\.?)\s*(\d{1,3}[а-яa-z]?))?(?!\w)", re.I,
)
HOUSE_LETTERS = str.maketrans("ABCEHKMOPTX", "АВСЕНКМОРТХ")


def _number(match):
    base, suffix, separator, unit, block = match.groups()
    value = f"{base}{suffix or ''}{separator or ''}{unit or ''}{'к' + block if block else ''}"
    return value.upper().translate(HOUSE_LETTERS).casefold()


def _words(text):
    normalized = re.sub(r"\bпр\s*-\s*т\b", "прт", text.casefold())
    normalized = normalized.replace("ё", "е").replace("і", "и").replace("ў", "у")
    return set(re.findall(r"[^\W\d]+", normalized)) - ADDRESS_TYPES


def _street_words(text, city):
    return (_words(text) - _words(city)) | set(re.findall(r"\b\d+\b", text))


def _city_matches(city, label):
    if _words(city) == _words(label) and _words(city):
        return True
    expected = city_point(city)
    return expected is not None and city_point(label.strip()) == expected


def _address_label(address, city):
    return ", ".join(part.strip() for part in UNIT.sub("", address).split(",")
                     if part.strip() and not REGION.search(part) and not _city_matches(city, part))


def _address_parts(address, city):
    address = _address_label(address, city)
    numbers = list(HOUSE_NUMBER.finditer(address))
    if not numbers:
        return None, set()
    number = numbers[-1]
    without_house = address[:number.start()] + address[number.end():]
    street = _street_words(without_house, city)
    if "кв" in street or "квартира" in street:
        return None, set()
    return _number(number), street


def _same_address(house, street, label, city):
    if not any(_city_matches(city, part.strip()) for part in label.split(",")):
        return False
    items = label.split(",")
    address = next((piece for piece in items if street <= _street_words(piece, city)), "")
    if not address:
        return False
    index = items.index(address)
    if _address_parts(address, city) != (house, street):
        neighbors = items[max(0, index - 1):index] + items[index + 1:index + 2]
        number = next((part.strip() for part in neighbors if HOUSE_NUMBER.fullmatch(part.strip())), None)
        address = f"{address} {number}" if number else address
    next_part = items[index + 1].strip() if index + 1 < len(items) else ""
    if re.fullmatch(r"(?:корпус|корп\.?|к\.?)\s*\d{1,3}[а-яa-z]?", next_part, re.I):
        address = f"{address} {next_part}"
    actual, named_street = _address_parts(address, city)
    return actual == house and street == named_street


def _street_aliases(features, city, street):
    """Translate only through name tags from the same OSM street."""
    roads = {}
    for feature in features[:8]:
        props = feature.get("properties", {})
        identity = props.get("osm_id")
        if (props.get("countrycode") == "BY" and _city_matches(city, props.get("city") or "")
                and props.get("osm_key") == "highway" and props.get("osm_type") == "W"
                and type(identity) is int and identity > 0):
            roads[identity] = props
    if not roads:
        return {}
    aliases = {}

    def collect(tags):
        names = [tags[key] for key in ("name", "name:ru", "name:be") if isinstance(tags.get(key), str)]
        if any(_street_words(name, city) == street for name in names):
            aliases.update((frozenset(_street_words(name, city)), name) for name in names)

    for props in roads.values():
        extra = props.get("extra")
        if isinstance(extra, dict):
            collect({**extra, "name": props.get("name")})
    if aliases:
        return aliases
    try:
        ids = ",".join(map(str, sorted(roads)))
        elements, _ = _elements(f"[out:json][timeout:5];way(id:{ids});out tags;")
    except RoutingUnavailable:
        return {}
    for element in elements:
        if (isinstance(element, dict) and element.get("type") == "way"
                and element.get("id") in roads and isinstance(element.get("tags"), dict)):
            collect(element["tags"])
    return aliases


def _city_bounds(city):
    lon, lat = city_point(city)
    return max(23.15, lon - .13), max(51.25, lat - .08), min(32.80, lon + .13), min(56.20, lat + .08)


def _alias_key(city, street):
    digest = hashlib.sha256(repr((city_point(city) or sorted(_words(city)), sorted(street))).encode()).hexdigest()
    return f"photon:aliases:v2:{digest}"


def street_matches(expected, actual, city):
    observed = frozenset(_street_words(actual, city))
    return observed == expected or observed in (cache.get(_alias_key(city, expected)) or {})


def address_region(label):
    return next((part.strip() for part in label.split(",") if REGION.search(part)), "")


def _catalog_aliases(city, streets):
    pending = {street for street in streets if street and cache.get(_alias_key(city, street)) is None}
    instance = settings.TRIPFORGE_ADDRESS_OVERPASS_INSTANCE
    if not pending or not city_point(city) or not instance:
        return
    # Literal tokens only. Returned complete names must also pass the local uniqueness check.
    tokens = sorted({max(street, key=lambda word: (len(word), word)) for street in pending})
    phrase = "|".join(re.escape(token).replace("и", "[иі]").replace("е", "[её]")
                      for token in tokens)
    west, south, east, north = _city_bounds(city)
    bbox = f"({south:.5f},{west:.5f},{north:.5f},{east:.5f})"
    query = "[out:json][timeout:5];(" + "".join(
        f'way["highway"]["{key}"~"{phrase}",i]{bbox};' for key in ("name", "name:ru", "name:be", "short_name")
    ) + ");out tags 240;"
    try:
        rows, _ = _elements(query, instance=instance, cooldown=3)
    except RoutingUnavailable:
        return
    if len(rows) >= 240:
        return
    options = {}
    for row in rows:
        tags = row.get("tags") if isinstance(row, dict) else None
        if not isinstance(tags, dict):
            continue
        names = [tags[key] for key in ("name:be", "name", "name:ru", "short_name")
                 if isinstance(tags.get(key), str)]
        if names:
            local = names[0]
            names_by_words = options.setdefault(local, {})
            for name in names:
                names_by_words.setdefault(frozenset(_street_words(name, city)), name)
    for street in pending:
        exact = [names for names in options.values() if street in names]
        # A long one-word abbreviation is safe only when it selects a single named road in the city search area.
        shortened = [names for names in options.values() if len(street) == 1 and len(next(iter(street))) >= 7
                     and any(street < spelling for spelling in names)]
        matches = exact or shortened
        if len(matches) == 1:
            cache.set(_alias_key(city, street), matches[0], 86400)
        else:
            cache.set(_alias_key(city, street), {}, 120)


def _photon_features(params):
    if not cache.add("photon:cooldown", 1, 1):
        sleep(1)
        if not cache.add("photon:cooldown", 1, 1):
            return None
    try:
        response = fetch_json("GET", PHOTON_URL, timeout=5, retries=0, params=params,
                              headers={"User-Agent": "TripForge/2.0 address lookup"})
    except ProviderResponseError:
        return None
    features = response.get("features") if isinstance(response, dict) else None
    return [feature for feature in features if isinstance(feature, dict)
            and isinstance(feature.get("properties"), dict)] if isinstance(features, list) else None


def photon_address(address, city):
    house, street = _address_parts(address, city)
    if not house or not street:
        return None
    region = address_region(address)
    digest = hashlib.sha256(repr((city_point(city) or sorted(_words(city)), sorted(street), region)).encode()).hexdigest()
    alias_key = _alias_key(city, street)
    aliases = cache.get(alias_key) or {}
    def cache_key(names):
        version = hashlib.sha256(repr(sorted(names.values())).encode()).hexdigest()[:10]
        return f"photon:address:v5:{digest}:{house}:{version}"

    key = cache_key(aliases)
    saved = cache.get(key)
    if saved is not None:
        return saved or None
    bounds = (23.15, 51.25, 32.80, 56.20)
    center = city_point(city)
    params = {"limit": 8, "countrycode": "BY"}
    if center:
        lon, lat = center
        bounds = (max(23.15, lon - .13), max(51.25, lat - .08), min(32.80, lon + .13), min(56.20, lat + .08))
        params.update(lon=lon, lat=lat)
    params["bbox"] = ",".join(f"{value:.5f}" for value in bounds)
    local_street = next(iter(aliases.values()), None)
    subject = f"{local_street} {house}" if local_street else _address_label(address, city)
    features = _photon_features({**params, "q": f"{subject}, {city}"})
    if features is None:
        return None
    matches = _matching_buildings(features, bounds, city, region, house, {frozenset(street), *aliases})
    if not matches and not aliases:
        aliases = _street_aliases(features, city, street)
        if not aliases and not any(feature["properties"].get("osm_key") == "highway" for feature in features):
            street_features = _photon_features({**params, "layer": "street", "q": f"{' '.join(sorted(street))}, {city}"})
            aliases = _street_aliases(street_features or (), city, street)
        if aliases:
            cache.set(alias_key, aliases, 86400)
            matches = _matching_buildings(features, bounds, city, region, house, set(aliases))
            local = next((name for words, name in aliases.items() if words != street), None)
            if not matches and local:
                translated = _photon_features({**params, "q": f"{local} {house}, {city}"})
                matches = _matching_buildings(translated or (), bounds, city, region, house, set(aliases))
    if matches:
        _, coordinates = min(matches, key=lambda match: match[0])
        if all(haversine_m(coordinates, other) <= 100 for _, other in matches):
            cache.set(cache_key(aliases), coordinates, 86400)
            return coordinates
    cache.set(key, False, 120)
    return None


def _matching_buildings(features, bounds, city, region, house, streets):
    matches = []
    for feature in features:
        try:
            properties = feature["properties"]
            provider_number = HOUSE_NUMBER.fullmatch(str(properties.get("housenumber") or "").strip())
            if (properties.get("countrycode") != "BY" or not provider_number or _number(provider_number) != house
                    or frozenset(_street_words(properties.get("street") or "", city)) not in streets
                    or not _city_matches(city, properties.get("city") or "")
                    or region and not _region_matches(region, properties.get("state") or "")
                    or feature["geometry"]["type"] != "Point"):
                continue
            longitude, latitude = validate_coordinate(feature["geometry"]["coordinates"])
            if bounds[0] <= longitude <= bounds[2] and bounds[1] <= latitude <= bounds[3]:
                coordinates = (round(latitude, 6), round(longitude, 6))
                matches.append(("building" != properties.get("osm_key"), coordinates))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return matches


def _region_matches(expected, actual):
    def stem(label):
        return _words(REGION.sub("", label))

    first, second = stem(expected), stem(actual)
    return bool(first and second) and (first == second or all(
        any(len(a) >= 4 and len(b) >= 4 and a[:4] == b[:4] for b in second) for a in first
    ))


class AddressResolver:
    def __init__(self, locate=geocode, *, max_addresses=6, max_photon=2):
        self.locate = locate
        self.attempted = {}
        self.photon_calls = 0
        self.max_addresses = max_addresses
        self.max_photon = max_photon
        self.catalog_rounds = 0
        self.catalog_next = 0
        self.catalog_streets = set()
        self.address_calls = 0
        self.attempted_aliases = {}
        self.nominatim_used = False

    def prepare(self, listings):
        if self.catalog_rounds >= 3 or monotonic() < self.catalog_next or not settings.TRIPFORGE_PHOTON_ENABLED:
            return
        candidates = [item for item in listings if item.address and item.latitude is None]
        if candidates:
            city = candidates[0].city
            streets = list(dict.fromkeys(frozenset(_address_parts(item.address, city)[1])
                                         for item in candidates if item.city == city))
            fresh = [street for street in streets if street and (city, street) not in self.catalog_streets][:8]
            if fresh:
                self.catalog_rounds += 1
                self.catalog_next = monotonic() + 3
                _catalog_aliases(city, fresh)
                self.catalog_streets.update((city, street) for street in fresh if cache.get(_alias_key(city, street)) is not None)

    def resolve(self, listing, *, reserve=0):
        if listing.latitude is not None and listing.longitude is not None:
            return listing, None
        if not listing.address:
            return listing, None
        house, street = _address_parts(listing.address, listing.city)
        if not house or not street:
            return listing, None
        key = (listing.city, house, tuple(sorted(street)))
        aliases = frozenset((cache.get(_alias_key(listing.city, street)) or {}).values())
        refreshed = bool(aliases and not self.attempted.get(key)
                         and self.attempted_aliases.get(key) != aliases)
        if (key not in self.attempted or refreshed) and self.address_calls < self.max_addresses - reserve:
            if reserve and settings.TRIPFORGE_PHOTON_ENABLED and self.photon_calls >= self.max_photon - reserve:
                return listing, None
            self.address_calls += 1
            self.attempted_aliases[key] = aliases
            self.attempted[key] = self._find(listing.address, listing.city)
        if key in self.attempted and self.attempted[key] is None and not reserve and not self.nominatim_used:
            from . import nominatim

            if nominatim.enabled():
                self.nominatim_used = True
                fallback = FallbackManager(attempts=1, seconds=5)
                point = fallback.attempt("housing_address", "Nominatim", lambda: nominatim.locate(
                    listing.city, listing.address, is_address=True, matches_name=lambda name: False,
                ))
                if point:
                    self.attempted[key] = (point[1], point[0], "Nominatim / OpenStreetMap")
        match = self.attempted.get(key)
        if match is None:
            return listing, None
        latitude, longitude, source = match
        return replace(listing, latitude=Decimal(str(latitude)), longitude=Decimal(str(longitude)),
                       coordinate_source=source, coordinate_precision="building"), source

    def _find(self, address, city):
        house, street = _address_parts(address, city)
        if not house or not street:
            return None
        try:
            match = self.locate(f"{address}, {city}", address_only=True)
            if _same_address(house, street, match.get("label", ""), city):
                return match["latitude"], match["longitude"], "HeiGIT"
        except RoutingUnavailable:
            pass
        from . import billing, geoapify, locationiq

        fallback = FallbackManager(attempts=2, seconds=8)
        for key, adapter, source in (
            ("geoapify", geoapify, geoapify.ATTRIBUTION),
            ("locationiq", locationiq, "LocationIQ / OpenStreetMap"),
        ):
            if billing.enabled(key):
                result = fallback.attempt("house", key, lambda: adapter.locate(
                    city, address, is_address=True, matches_name=lambda name: False,
                ))
                if result:
                    return result[1], result[0], source
        if settings.TRIPFORGE_PHOTON_ENABLED and self.photon_calls < self.max_photon:
            self.photon_calls += 1
            result = photon_address(address, city)
            if result is not None:
                return (*result, "Photon / OpenStreetMap")
        return None
