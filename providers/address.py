"""Resolve the building of a listing. City centres are never address results."""

import hashlib
import re
from dataclasses import replace
from decimal import Decimal
from time import sleep

from django.conf import settings
from django.core.cache import cache

from accommodations.engine import haversine_m

from .cities import city_point
from .evidence import location_matches
from .heigit import RoutingUnavailable, geocode, validate_coordinate
from .http import ProviderResponseError, fetch_json

PHOTON_URL = "https://photon.komoot.io/api/"
ADDRESS_TYPES = {
    "ул", "улица", "вулица", "вул", "проспект", "праспект", "пр", "просп", "прт",
    "переулок", "завулак", "пер", "зав", "дом", "д", "будинок", "буд", "корп", "корпус", "к",
}
HOUSE_NUMBER = re.compile(
    r"(?<!\w)(\d{1,4})([а-яa-z])?(?:\s*([/-])\s*(\d{1,3}[а-яa-z]?)"
    r"|[\s,]*(?:корпус|корп\.?|[кk]\.?)\s*(\d{1,3}[а-яa-z]?))?(?!\w)", re.I,
)
HOUSE_LETTERS = str.maketrans("ABCEHKMOPTX", "АВСЕНКМОРТХ")
GRODNO_NAMES = {"гродно", "гродна", "grodno", "hrodna"}
GORKY_ALIASES = ({"максима", "горького"}, {"максима", "горкага"})


def _number(match):
    base, suffix, separator, unit, block = match.groups()
    value = f"{base}{suffix or ''}{separator or ''}{unit or ''}{'к' + block if block else ''}"
    return value.upper().translate(HOUSE_LETTERS).casefold()


def _words(text):
    normalized = re.sub(r"\bпр\s*-\s*т\b", "прт", text.casefold())
    normalized = normalized.replace("ё", "е").replace("і", "и").replace("ў", "у")
    return set(re.findall(r"[^\W\d]+", normalized)) - ADDRESS_TYPES


def _street_words(text, city):
    words = _words(text) - _words(city)
    if city.casefold().strip() in GRODNO_NAMES and words in GORKY_ALIASES:
        words = GORKY_ALIASES[0].copy()
    return words | set(re.findall(r"\b\d+\b", text))


def _address_parts(address, city):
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
    if not location_matches(city, label):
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


def photon_address(address, city):
    house, street = _address_parts(address, city)
    if not house or not street:
        return None
    digest = hashlib.sha256(repr((sorted(_words(city)), sorted(street), house)).encode()).hexdigest()
    key = f"photon:address:v3:{digest}"
    saved = cache.get(key)
    if saved is not None:
        return saved or None
    if not cache.add("photon:cooldown", 1, 1):
        sleep(1)
        if not cache.add("photon:cooldown", 1, 1):
            return None
    bounds = (23.15, 51.25, 32.80, 56.20)
    center = city_point(city)
    query = f"{address}, {city}"
    if city.casefold().strip() in GRODNO_NAMES and street == GORKY_ALIASES[0]:
        query = f"вуліца Максіма Горкага {house}, Гродна"
    params = {"q": query, "limit": 5}
    if center:
        lon, lat = center
        bounds = (max(23.15, lon - .13), max(51.25, lat - .08), min(32.80, lon + .13), min(56.20, lat + .08))
        params.update(lon=lon, lat=lat)
    params["bbox"] = ",".join(f"{value:.5f}" for value in bounds)
    try:
        response = fetch_json("GET", PHOTON_URL, timeout=5, retries=0, params=params,
                              headers={"User-Agent": "TripForge/2.0 address lookup"})
    except ProviderResponseError:
        return None
    if not isinstance(response, dict) or not isinstance(response.get("features"), list):
        return None
    matches = []
    for feature in response["features"][:5]:
        try:
            properties = feature["properties"]
            provider_number = HOUSE_NUMBER.fullmatch(str(properties.get("housenumber") or "").strip())
            if (properties.get("countrycode") != "BY" or not provider_number or _number(provider_number) != house
                    or street != _street_words(properties.get("street") or "", city)
                    or not location_matches(city, properties.get("city") or properties.get("district") or "")
                    or feature["geometry"]["type"] != "Point"):
                continue
            longitude, latitude = validate_coordinate(feature["geometry"]["coordinates"])
            if bounds[0] <= longitude <= bounds[2] and bounds[1] <= latitude <= bounds[3]:
                coordinates = (round(latitude, 6), round(longitude, 6))
                matches.append(("building" != properties.get("osm_key"), coordinates))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    if matches:
        _, coordinates = min(matches, key=lambda match: match[0])
        if all(haversine_m(coordinates, other) <= 100 for _, other in matches):
            cache.set(key, coordinates, 86400)
            return coordinates
    cache.set(key, False, 1800)
    return None


class AddressResolver:
    def __init__(self, locate=geocode, *, max_addresses=6, max_photon=2):
        self.locate = locate
        self.attempted = {}
        self.photon_calls = 0
        self.max_addresses = max_addresses
        self.max_photon = max_photon

    def resolve(self, listing):
        if listing.latitude is not None and listing.longitude is not None:
            return listing, None
        if not listing.address:
            return listing, None
        house, street = _address_parts(listing.address, listing.city)
        if not house or not street:
            return listing, None
        key = (listing.city, house, tuple(sorted(street)))
        if key not in self.attempted and len(self.attempted) < self.max_addresses:
            self.attempted[key] = self._find(listing.address, listing.city)
        match = self.attempted.get(key)
        if match is None:
            return listing, None
        latitude, longitude, source = match
        return replace(listing, latitude=Decimal(str(latitude)), longitude=Decimal(str(longitude))), source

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
        if settings.TRIPFORGE_PHOTON_ENABLED and self.photon_calls < self.max_photon:
            self.photon_calls += 1
            result = photon_address(address, city)
            if result is not None:
                return (*result, "Photon / OpenStreetMap")
        return None
