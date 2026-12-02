"""City centres from the attributed Belarus GeoNames extract."""

import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _city_points():
    path = Path(__file__).with_name("data") / "by_cities.json"
    candidates = {}
    for row in json.loads(path.read_text(encoding="utf-8")):
        for alias in row["aliases"]:
            candidates.setdefault(alias, set()).add(tuple(row["point"]))
    return {name: next(iter(points)) for name, points in candidates.items() if len(points) == 1}


def city_point(name):
    return _city_points().get(" ".join(name.casefold().split()))
