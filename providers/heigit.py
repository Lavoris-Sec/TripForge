"""Use fixed HeiGIT endpoints and keep API keys in request headers."""

import hashlib
from math import ceil, isfinite

from django.conf import settings
from django.core.cache import cache

from .cities import city_point
from .http import ProviderResponseError, fetch_json

API_ROOT = "https://api.heigit.org"


class RoutingUnavailable(Exception):
    """A provider is disabled, unavailable or returned an unusable result."""


def _request_data(path, *, query=None, payload=None):
    if not settings.HEIGIT_API_KEY:
        raise RoutingUnavailable("Геосервисы отключены. Ключ HeiGIT не настроен.")
    headers = {
        "Authorization": settings.HEIGIT_API_KEY, "Accept": "application/json, application/geo+json",
        "User-Agent": "TripForge/2.0",
    }
    try:
        return fetch_json(
            "GET" if payload is None else "POST", API_ROOT + path, timeout=4,
            params=query, headers=headers, payload=payload,
        )
    except ProviderResponseError as error:
        if error.status in (401, 403):
            raise RoutingUnavailable("HeiGIT отклонил запрос. Проверьте ключ и разрешения сервиса.") from None
        if error.status == 429:
            raise RoutingUnavailable("Лимит запросов HeiGIT исчерпан. Повторите позже.") from None
        raise RoutingUnavailable("Геосервис временно недоступен.") from None


def validate_coordinate(coordinate):
    lon, lat = coordinate
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in (lon, lat)):
        raise ValueError
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise ValueError
    return lon, lat


def geocode(text, *, city_only=False, address_only=False):
    normalized = " ".join(text.split())
    digest = hashlib.sha256(normalized.casefold().encode("utf-8")).hexdigest()
    key = f"heigit:geocode:by:{city_only}:{address_only}:{digest}"
    if not settings.HEIGIT_API_KEY:
        raise RoutingUnavailable("Геокодирование отключено. Ключ HeiGIT не настроен.")
    cached = cache.get(key)
    if cached is not None:
        return cached
    query = {"text": normalized, "boundary.country": "BY", "size": 1}
    if city_only:
        query["layers"] = "locality,localadmin"
    elif address_only:
        query["layers"] = "address"
    data = _request_data("/pelias/v1/search", query=query)
    try:
        feature = data["features"][0]
        properties = feature["properties"]
        if feature["geometry"]["type"] != "Point" or properties["country_a"] != "BLR":
            raise ValueError
        if address_only and properties.get("layer") != "address":
            raise ValueError
        lon, lat = validate_coordinate(feature["geometry"]["coordinates"])
        label = properties["label"]
        if not isinstance(label, str):
            raise ValueError
        if city_only:
            found_name = properties["name"]
            if not isinstance(found_name, str):
                raise ValueError
            expected = city_point(normalized)
            if found_name.casefold() != normalized.casefold() and (expected is None or city_point(found_name) != expected):
                raise ValueError
        match = {"longitude": round(lon, 6), "latitude": round(lat, 6), "label": label[:200]}
    except (IndexError, KeyError, TypeError, ValueError):
        if address_only:
            raise RoutingUnavailable("HeiGIT не нашёл точный адрес. Проверьте адрес или укажите координаты на карте.") from None
        raise RoutingUnavailable("Геосервис не вернул подходящего адреса в Беларуси.") from None
    cache.set(key, match, timeout=600)
    return match


def directions(profile, points):
    if profile not in {"driving-car", "cycling-regular", "foot-walking"} or not 2 <= len(points) <= 25:
        raise RoutingUnavailable("Для маршрута нужны от 2 до 25 точек и поддерживаемый транспорт.")
    try:
        coordinates = [validate_coordinate(point) for point in points]
    except (TypeError, ValueError):
        raise RoutingUnavailable("Проверьте координаты маршрута.") from None
    if len(set(coordinates)) < 2:
        raise RoutingUnavailable("Для маршрута нужны разные точки.")
    data = _request_data(f"/openrouteservice/v2/directions/{profile}/geojson", payload={"coordinates": coordinates})
    try:
        feature = data["features"][0]
        geometry = feature["geometry"]
        if geometry["type"] != "LineString" or len(geometry["coordinates"]) < 2:
            raise ValueError
        route = [validate_coordinate(point) for point in geometry["coordinates"]]
        summary = feature["properties"]["summary"]
        distance = float(summary["distance"])
        duration = float(summary["duration"])
        if not (isfinite(distance) and distance >= 0 and isfinite(duration) and duration >= 0):
            raise ValueError
        return {"points": route, "meters": round(distance), "seconds": round(duration), "profile": profile}
    except (IndexError, KeyError, TypeError, ValueError, OverflowError):
        raise RoutingUnavailable("Геосервис не вернул маршрут с расстоянием и временем.") from None


def walking_diameter(points):
    """Return the largest directed walking distance across every pair, in metres."""
    try:
        if not 2 <= len(points) <= 6:
            raise ValueError
        coordinates = [validate_coordinate(point) for point in points]
    except (TypeError, ValueError):
        raise RoutingUnavailable("Для пешеходных расстояний нужны координаты всех объектов.") from None
    data = _request_data("/openrouteservice/v2/matrix/foot-walking", payload={
        "locations": coordinates, "metrics": ["distance"], "units": "m",
    })
    try:
        table = data["distances"]
        size = len(points)
        if len(table) != size or any(len(row) != size for row in table):
            raise ValueError
        distances = [float(table[i][j]) for i in range(size) for j in range(size) if i != j]
        if any(not isfinite(value) or value < 0 for value in distances):
            raise ValueError
        return ceil(max(distances))
    except (IndexError, KeyError, TypeError, ValueError, OverflowError):
        raise RoutingUnavailable("Геосервис не вернул пешеходные расстояния для всех пар.") from None
