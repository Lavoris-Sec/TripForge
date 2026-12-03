"""Belarus geocoding, nearby places and two-point routing via Geoapify."""

import hashlib
from math import isfinite

from django.conf import settings
from django.utils import timezone

from . import billing, nominatim
from .address import _address_parts, _city_matches, _region_matches, address_region
from .contracts import HousingReference, HousingType
from .heigit import validate_coordinate
from .overpass import daily_hours
from .tavily import plain_text

BASE = "https://api.geoapify.com"
ATTRIBUTION = "Geoapify / OpenStreetMap"
MODES = {"driving-car": "drive", "cycling-regular": "bicycle", "foot-walking": "walk"}
PLACE_LABELS = {"entertainment.museum": "музей", "leisure.park": "парк", "catering.cafe": "кафе",
                "catering.restaurant": "ресторан", "tourism.attraction": "достопримечательность"}


def _features(path, params, *, cost=1, version="v1"):
    data = billing.request("geoapify", cost, "GET", f"{BASE}/{version}/{path}", timeout=6,
                           params={**params, "apiKey": settings.GEOAPIFY_API_KEY})
    features = data.get("features") if isinstance(data, dict) else None
    return features if isinstance(features, list) else []


def _point(row):
    longitude, latitude = validate_coordinate([row.get("lon"), row.get("lat")])
    if row.get("country_code") != "by" or not (23 <= longitude <= 33 and 51 <= latitude <= 57):
        raise ValueError
    return longitude, latitude


def _city(row):
    return next((row[key] for key in ("city", "town", "village", "municipality") if isinstance(row.get(key), str)), "")


def locate(city, label, *, is_address, matches_name):
    rows = _features("geocode/search", {"text": f"{label}, {city}, Беларусь", "lang": "ru",
                                       "filter": "countrycode:by", "limit": 4})
    expected = _address_parts(label, city) if is_address else None
    points = []
    for feature in rows[:4]:
        try:
            row = feature["properties"]
            region = address_region(label)
            if not _city_matches(city, _city(row)) or region and not _region_matches(region, row.get("state", "")):
                continue
            point = _point(row)
            if is_address:
                if (row.get("result_type") != "building" or not all(expected)
                        or row.get("rank", {}).get("match_type") not in {"full_match", "match_by_building"}):
                    continue
                address = {"country_code": "by", "city": _city(row), "road": row.get("street", ""), "state": row.get("state", ""),
                           "house_number": row.get("housenumber")}
                if not nominatim._check({"address": address, "addresstype": "building",
                                         "lon": point[0], "lat": point[1]}, city, expected, matches_name, region=region):
                    continue
            elif (row.get("result_type") not in {"amenity", "building"}
                  or not isinstance(row.get("name"), str) or not matches_name(row["name"])):
                continue
            points.append(point)
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return nominatim.unique_point(points)


def suggestions(query, city):
    params = {"text": f"{city}, {query}" if city else query, "lang": "ru", "filter": "countrycode:by", "limit": 5}
    if not city:
        params["type"] = "city"
    elif not any(c.isdigit() for c in query):
        params["type"] = "street"
    rows = _features("geocode/autocomplete", params)
    items = []
    for feature in rows[:5]:
        try:
            row = feature["properties"]
            coords = _point(row)
            locality = _city(row)
            display = plain_text(row.get("formatted"), 200)
            if not locality or not display:
                continue
            if not city and row.get("result_type") == "city":
                items.append((locality, "", display, None))
            elif city and _city_matches(city, locality) and row.get("street"):
                label = plain_text(f"{row['street']} {row.get('housenumber') or ''}", 200)
                precise = row.get("result_type") == "building" and row.get("housenumber")
                items.append((city, label, display, coords if precise else None))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return items


def nearby(city, center, *, housing=False, category=None):
    if not center:
        return ()
    lon, lat = validate_coordinate(center)
    categories = category or ("accommodation.hotel" if housing else "tourism.attraction,leisure.park,entertainment.museum")
    rows = _features("places", {"categories": categories, "filter": f"circle:{lon},{lat},5000",
                                "bias": f"proximity:{lon},{lat}", "limit": 12}, version="v2")
    items = {}
    for feature in rows[:12]:
        try:
            row = feature["properties"]
            lon, lat = _point(row)
            identifier = row["place_id"]
            name = plain_text(row.get("name"), 200)
            if not name or not _city_matches(city, _city(row)) or not isinstance(identifier, str) or len(identifier) > 200:
                continue
            raw = row.get("datasource", {}).get("raw", {})
            kind = raw.get("osm_type")
            osm_id = str(raw.get("osm_id", ""))
            url = (f"https://www.openstreetmap.org/{kind}/{osm_id}"
                   if kind in {"node", "way", "relation"} and osm_id.isascii() and osm_id.isdigit()
                   else f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}")
            if housing:
                items[identifier] = HousingReference(name, url, HousingType.HOTEL,
                                                    plain_text(row.get("formatted"), 200), lat, lon, None,
                                                    timezone.now(), "geoapify")
            else:
                kinds = row.get("categories") or ()
                label = next((title for code, title in PLACE_LABELS.items() if code in kinds), "интересное место")
                items[identifier] = {"external_id": hashlib.sha256(identifier.encode()).hexdigest(),
                                     "source": "geoapify", "name": name[:120],
                                     "category": label,
                                     "latitude": lat, "longitude": lon, "source_url": url,
                                     "address": plain_text(row.get("formatted"), 200),
                                     **daily_hours(raw.get("opening_hours", ""))}
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return tuple(items.values())


def directions(profile, points):
    if profile not in MODES or len(points) != 2 or points[0] == points[1]:
        return None
    coordinates = [validate_coordinate(point) for point in points]
    if any(not (23 <= lon <= 33 and 51 <= lat <= 57) for lon, lat in coordinates):
        return None
    waypoints = "|".join(f"{lat},{lon}" for lon, lat in coordinates)
    # Reserve for the leg and a distance surcharge, including substantial detours.
    rows = _features("routing", {"waypoints": waypoints, "mode": MODES[profile]}, cost=5)
    try:
        feature = rows[0]
        geometry = feature["geometry"]
        if geometry["type"] not in {"LineString", "MultiLineString"}:
            return None
        lines = geometry["coordinates"] if geometry["type"] == "MultiLineString" else [geometry["coordinates"]]
        path = [validate_coordinate(point) for line in lines for point in line]
        props = feature["properties"]
        meters, seconds = float(props["distance"]), float(props["time"])
        if len(path) >= 2 and all(isfinite(value) and value > 0 for value in (meters, seconds)):
            return {"points": path, "meters": round(meters), "seconds": round(seconds),
                    "profile": profile, "source": ATTRIBUTION}
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        pass
    return None
