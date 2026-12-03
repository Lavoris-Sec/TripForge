"""Resolve the building of a listing. City centres are never address results."""

import hashlib
import re
from dataclasses import replace
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache

from .evidence import location_matches
from .heigit import RoutingUnavailable, geocode, validate_coordinate
from .http import ProviderResponseError, fetch_json

PHOTON_URL = "https://photon.komoot.io/api/"
ADDRESS_TYPES = {"ул", "улица", "вулица", "вул", "проспект", "пр", "просп", "прт", "переулок", "пер", "дом", "д"}
HOUSE_NUMBER = re.compile(r"(?<!\w)(\d{1,4}[а-яa-z]?(?:[/к]\d{1,3})?)(?!\w)", re.I)


def _words(text):
    normalized = text.casefold().replace("ё", "е").replace("і", "и")
    return set(re.findall(r"[^\W\d]+", normalized)) - ADDRESS_TYPES


def _address_parts(address, city):
    numbers = list(HOUSE_NUMBER.finditer(address))
    if not numbers:
        return None, set()
    street = _words(address) - _words(city)
    return numbers[-1][1].casefold(), street


def _same_address(house, street, label, city):
    return (any(match[1].casefold() == house for match in HOUSE_NUMBER.finditer(label))
            and bool(street) and street <= _words(label) and location_matches(city, label))


def photon_address(address, city):
    house, street = _address_parts(address, city)
    if not house or not street:
        return None
    digest = hashlib.sha256(f"{city}\0{address}".casefold().encode()).hexdigest()
    key = f"photon:address:{digest}"
    saved = cache.get(key)
    if saved is not None:
        return saved or None
    if not cache.add("photon:cooldown", 1, 2):
        return None
    try:
        response = fetch_json("GET", PHOTON_URL, timeout=4, retries=0, params={
            "q": f"{address}, {city}", "limit": 4, "bbox": "23.15,51.25,32.80,56.20",
        }, headers={"User-Agent": "TripForge/2.0 address lookup"})
    except ProviderResponseError:
        return None
    if not isinstance(response, dict) or not isinstance(response.get("features"), list):
        return None
    for feature in response["features"][:4]:
        try:
            properties = feature["properties"]
            if (properties.get("countrycode") != "BY" or str(properties.get("housenumber", "")).casefold() != house
                    or not street <= _words(properties.get("street") or "")
                    or not location_matches(city, properties.get("city") or properties.get("district") or "")
                    or feature["geometry"]["type"] != "Point"):
                continue
            longitude, latitude = validate_coordinate(feature["geometry"]["coordinates"])
            if 23.15 <= longitude <= 32.80 and 51.25 <= latitude <= 56.20:
                coordinates = (round(latitude, 6), round(longitude, 6))
                cache.set(key, coordinates, 86400)
                return coordinates
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    cache.set(key, False, 1800)
    return None


class AddressResolver:
    def __init__(self, locate=geocode):
        self.locate = locate
        self.attempted = {}
        self.photon_calls = 0

    def resolve(self, listing):
        if listing.latitude is not None and listing.longitude is not None:
            return listing, None
        if not listing.address:
            return listing, None
        key = (listing.city, listing.address.casefold())
        if key not in self.attempted and len(self.attempted) < 6:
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
        if settings.TRIPFORGE_PHOTON_ENABLED and self.photon_calls < 2:
            self.photon_calls += 1
            result = photon_address(address, city)
            if result is not None:
                return (*result, "Photon / OpenStreetMap")
        return None
