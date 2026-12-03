"""Fetch a limited set of public nearby sights via the documented Overpass API."""

import hashlib
import re
from datetime import datetime, timezone
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache

from .cities import city_point
from .contracts import Diagnostic, HousingReference, HousingType, Listing, PriceUnit, Provenance, SearchResult
from .heigit import RoutingUnavailable, validate_coordinate
from .http import ProviderResponseError, fetch_json

ENDPOINTS = {
    "fossgis": "https://overpass-api.de/api/interpreter",
    "private-coffee": "https://overpass.private.coffee/api/interpreter",
    "dresel-europe": "https://ovp.dresel.systems/api/interpreter",
}
SIGHT_FILTERS = (
    '["tourism"~"^(attraction|museum|gallery|viewpoint|artwork|theme_park|zoo)$"]',
    '["leisure"~"^(park|water_park|nature_reserve)$"]',
    '["amenity"~"^(cafe|restaurant|cinema|theatre)$"]',
)
SIGHT_LABELS = {
    "cafe": "кафе", "restaurant": "ресторан", "cinema": "кинотеатр", "theatre": "театр",
    "park": "парк", "water_park": "аквапарк", "nature_reserve": "заповедник", "museum": "музей",
    "attraction": "достопримечательность", "gallery": "галерея", "viewpoint": "смотровая площадка",
    "artwork": "искусство", "theme_park": "парк развлечений", "zoo": "зоопарк",
}
HOUSING_TYPES = {
    "hotel": HousingType.HOTEL, "motel": HousingType.HOTEL, "hostel": HousingType.HOSTEL,
    "guest_house": HousingType.ROOM, "apartment": HousingType.APARTMENT, "chalet": HousingType.HOUSE,
}
HOUSING_FILTER = '["tourism"~"^(hotel|motel|hostel|guest_house|apartment|chalet)$"]'


def _elements(query, *, instance=None, cooldown=60):
    if instance is None and not settings.TRIPFORGE_OVERPASS_ENABLED:
        raise RoutingUnavailable("Поиск по OpenStreetMap отключён.")
    instance = instance or settings.TRIPFORGE_OVERPASS_INSTANCE
    endpoint = ENDPOINTS.get(instance)
    if endpoint is None:
        raise RoutingUnavailable("Настройте разрешённый экземпляр Overpass.")
    digest = hashlib.sha256(query.encode("utf-8")).hexdigest()
    key = f"overpass:v3:{instance}:{digest}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    if not cache.add(f"overpass:cooldown:{instance}", 1, timeout=cooldown):
        raise RoutingUnavailable("Повторите поиск OpenStreetMap немного позже.")
    try:
        response = fetch_json("GET", endpoint, timeout=10, params={"data": query}, headers={"User-Agent": "TripForge/2.0"})
        elements = response["elements"]
        if not isinstance(elements, list) or response.get("remark"):
            raise ValueError
    except ProviderResponseError as error:
        if error.status in (403, 429):
            cache.set(f"overpass:cooldown:{instance}", 1, timeout=600)
        detail = {
            "timeout": "Истекло время ожидания ответа",
            "network": "Не удалось установить сетевое соединение",
            "invalid_response": "Ответ не удалось прочитать",
        }[error.reason]
        status = f"HTTP {error.status}" if error.status else detail
        raise RoutingUnavailable(f"Overpass ({instance}) недоступен. {status}.") from None
    except (KeyError, TypeError, ValueError):
        raise RoutingUnavailable(f"Overpass ({instance}) вернул неполный ответ.") from None
    result = (elements, datetime.now(timezone.utc))
    cache.set(key, result, timeout=3600)
    return result


def _search(filters, *, city=None, coordinates=None):
    if coordinates is None and city:
        coordinates = city_point(city)
    if coordinates is None:
        raise RoutingUnavailable("Город отсутствует в справочнике. Укажите точку назначения на маршруте.")
    longitude, latitude = validate_coordinate(coordinates)
    area = f"around:1500,{latitude:.4f},{longitude:.4f}"
    statements = "".join(f'nwr({area}){tag}["name"];' for tag in filters)
    return _elements(f"[out:json][timeout:8];({statements});out center 30;")


def _named_elements(elements):
    for entry in elements:
        try:
            kind, identifier = entry["type"], entry["id"]
            if kind not in {"node", "way", "relation"} or type(identifier) is not int or identifier <= 0:
                continue
            point = entry.get("center", entry)
            lon, lat = validate_coordinate((point["lon"], point["lat"]))
            tags = entry["tags"]
            name = tags.get("name:ru") or tags["name"]
            if not isinstance(name, str) or not name.strip():
                continue
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        yield {
            "external_id": f"{kind}/{identifier}", "name": name[:120],
            "longitude": round(lon, 6), "latitude": round(lat, 6),
            "category": next((str(tags[key])[:60] for key in ("tourism", "leisure", "amenity") if key in tags), ""),
            "source_url": f"https://www.openstreetmap.org/{kind}/{identifier}",
        }, tags


def _sight_filters(interests):
    # Prefer the category explicitly requested, without interpolating user text into QL.
    words = interests.casefold()
    filters = []
    if any(fragment in words for fragment in ("кафе", "ресторан", "кино", "театр")):
        filters.append(SIGHT_FILTERS[2])
    if any(fragment in words for fragment in ("парк", "природ", "заповед")):
        filters.append(SIGHT_FILTERS[1])
    if "музе" in words:
        filters.append('["tourism"="museum"]')
    return filters or SIGHT_FILTERS


def daily_hours(value):
    """Keep only an unambiguous daily interval; weekly schedules need a parser."""
    hours = re.fullmatch(r"((?:[01][0-9]|2[0-3]):[0-5][0-9])-((?:[01][0-9]|2[0-3]):[0-5][0-9])", str(value))
    return dict(zip(("open_from", "open_until"), hours.groups(), strict=True)) if hours and hours[1] < hours[2] else {}


def _sight_records(elements):
    results = []
    for record, tags in _named_elements(elements):
        if tags.get("tourism") in HOUSING_TYPES:
            continue
        record["category"] = SIGHT_LABELS.get(record["category"], record["category"])
        street, number = (str(tags.get(tag, "")).strip() for tag in ("addr:street", "addr:housenumber"))
        record["address"] = " ".join(filter(None, (street, number)))[:200]
        record.update(daily_hours(tags.get("opening_hours", "")))
        results.append(record)
    return results


def nearby_sights(longitude=None, latitude=None, *, city=None, interests=""):
    coordinates = (longitude, latitude) if longitude is not None else None
    elements, _ = _search(_sight_filters(interests), city=city, coordinates=coordinates)
    return _sight_records(elements)


def known_opening_hours(identifiers):
    """Request only predefined OSM objects that are missing hours in the draft."""
    wanted = {value for value in identifiers[:3] if isinstance(value, str)
              and re.fullmatch(r"(?:node|way|relation)/[1-9][0-9]{0,15}", value)}
    if not wanted or not settings.TRIPFORGE_OVERPASS_ENABLED:
        return {}
    selects = "".join(f"{kind}(id:{identifier});" for kind, identifier in (item.split("/") for item in sorted(wanted)))
    rows, _ = _elements(f"[out:json][timeout:4];({selects});out center;")
    return {entry["external_id"]: (entry["open_from"], entry["open_until"])
            for entry in _sight_records(rows) if entry["external_id"] in wanted and "open_from" in entry}


def trip_discovery(criteria, coordinates, interests):
    """Fetch housing and places in one Overpass call under the provider cooldown."""
    sights, housing = [], []
    if coordinates is None:
        coordinates = city_point(criteria.city)
    if coordinates is None:
        raise RoutingUnavailable("Укажите координаты города для поиска по OpenStreetMap.")
    longitude, latitude = validate_coordinate(coordinates)
    area = f"around:1500,{latitude:.4f},{longitude:.4f}"
    # Separate output limits so that a dense group of attractions cannot hide lodging.
    sight_queries = "".join(f'nwr({area}){tag}["name"];' for tag in _sight_filters(interests))
    query = f'[out:json][timeout:8];nwr({area}){HOUSING_FILTER}["name"];out center 30;({sight_queries});out center 30;'
    elements, fetched_at = _elements(query)
    for element in elements:
        if isinstance(element, dict) and isinstance(element.get("tags"), dict):
            (housing if element["tags"].get("tourism") in HOUSING_TYPES else sights).append(element)
    return OpenStreetMapHousing.normalize(criteria, housing, fetched_at), _sight_records(sights)


class OpenStreetMapHousing:
    source = "osm"

    def __init__(self, coordinates=None):
        self.coordinates = coordinates

    def search(self, criteria):
        try:
            elements, fetched_at = _search((HOUSING_FILTER,), city=criteria.city, coordinates=self.coordinates)
        except RoutingUnavailable as error:
            return SearchResult(diagnostics=(Diagnostic(self.source, "unavailable", str(error)),), complete=False)
        return self.normalize(criteria, elements, fetched_at)

    @staticmethod
    def normalize(criteria, elements, fetched_at):
        records, references = [], []
        for item, tags in _named_elements(elements):
            kind = HOUSING_TYPES.get(tags.get("tourism"))
            if kind is None:
                continue
            capacity = tags.get("capacity:persons", "")
            capacity = int(capacity) if isinstance(capacity, str) and re.fullmatch(r"[1-9][0-9]{0,2}|1000", capacity) else None
            street, number = (str(tags.get(tag, "")).strip() for tag in ("addr:street", "addr:housenumber"))
            address = " ".join(filter(None, (street, number)))[:200] or None
            price = re.fullmatch(r"([0-9]{1,7}(?:\.[0-9]{1,2})?) BYN/night", str(tags.get("charge", "")))
            if not price or capacity is None or kind not in {HousingType.APARTMENT, HousingType.HOUSE}:
                references.append(HousingReference(
                    item["name"], item["source_url"], kind, address, item["latitude"], item["longitude"],
                    capacity, fetched_at,
                ))
                continue
            records.append(Listing(
                source="osm", external_id=item["external_id"], source_url=item["source_url"],
                title=item["name"], type=kind, city=criteria.city, address=address,
                latitude=Decimal(str(item["latitude"])), longitude=Decimal(str(item["longitude"])), capacity=capacity,
                room_count=None, price=Decimal(price[1]), currency="BYN", price_unit=PriceUnit.NIGHT,
                fees=None, price_from=False, fetched_at=fetched_at, provenance=Provenance.LIVE,
            ))
        return SearchResult(tuple(records), (
            Diagnostic("osm", "ok", f"С ценой и вместимостью: {len(records)}. Справочных объектов: {len(references)}."),
        ), references=tuple(references))
