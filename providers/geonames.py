"""Nearby references from the licensed GeoNames snapshot of Belarus."""

import json
from datetime import datetime
from functools import lru_cache
from math import cos, hypot, radians
from pathlib import Path

from .cities import city_point
from .contracts import HousingReference, HousingType

LABELS = {
    "MUS": "музей", "PRK": "парк", "NPRK": "национальный парк", "REST": "ресторан",
    "THTR": "театр", "ZOO": "зоопарк", "AMTH": "амфитеатр", "CSTL": "замок",
    "MNMT": "памятник", "HSTS": "историческое место",
}


@lru_cache(maxsize=1)
def _snapshot():
    path = Path(__file__).with_name("data") / "by_venues.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["venues"], datetime.fromisoformat(data["metadata"]["retrieved_at"])


def _nearby(city, coordinates, categories):
    centre = coordinates or city_point(city)
    if centre is None:
        return []
    venues, _ = _snapshot()
    longitude, latitude = centre
    scale = cos(radians(latitude))
    nearby = []
    for venue in venues:
        if venue["category"] not in categories:
            continue
        lon, lat = venue["point"]
        distance_km = 111.2 * hypot((lon - longitude) * scale, lat - latitude)
        if distance_km <= 5:
            nearby.append((distance_km, venue["id"], venue))
    return [venue for _, _, venue in sorted(nearby)[:30]]


def housing_references(city, coordinates=None):
    _, retrieved_at = _snapshot()
    return tuple(
        HousingReference(
            row["title"], f"https://www.geonames.org/{row['id']}/", HousingType.HOTEL,
            None, row["point"][1], row["point"][0], None, retrieved_at, source="geonames",
        )
        for row in _nearby(city, coordinates, {"HTL"})
    )


def place_references(city, coordinates=None, *, interests=""):
    words = interests.casefold()
    preferred = set()
    for prefix, categories in (
        ("музе", {"MUS"}), ("парк", {"PRK", "NPRK"}), ("кафе", {"REST"}), ("ресторан", {"REST"}),
        ("театр", {"THTR", "AMTH"}), ("истори", {"HSTS", "CSTL", "MNMT"}),
    ):
        if prefix in words:
            preferred.update(categories)
    return [
        {
            "external_id": str(row["id"]), "name": row["title"], "source": "geonames",
            "category": LABELS[row["category"]], "longitude": row["point"][0], "latitude": row["point"][1],
            "source_url": f"https://www.geonames.org/{row['id']}/",
        }
        for row in _nearby(city, coordinates, preferred or LABELS)
    ]
