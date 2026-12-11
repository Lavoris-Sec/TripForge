"""City centres from the attributed Belarus GeoNames extract."""

import json
import re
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


@lru_cache(maxsize=256)
def city_aliases(name):
    centre = city_point(name)
    if centre is None:
        return ()
    return tuple(alias for alias, point in _city_points().items() if point == centre)


_CITIES = ("Минск", "Гродно", "Брест", "Витебск", "Гомель", "Могилёв")


def split_endpoint(value):
    """Split clear city hints in old records and in a combined form entry."""
    value = " ".join(value.split())
    city_prefix = r"(?:г\.\s*|(?:г|город|горад)\s+)"
    clean = re.sub(rf"^{city_prefix}", "", value, flags=re.I)
    if not city_point(clean):
        tagged = list(re.finditer(rf"(?<!\w){city_prefix}([^,;]+)", value, re.I))
        parts = [(m[1], value[:m.start()] + value[m.end():]) for m in tagged]
        if not parts and "," in value:
            parts = [(part.strip(), ", ".join(piece for j, piece in enumerate(value.split(",")) if j != i))
                     for i, part in enumerate(value.split(","))]
        for candidate, endpoint in parts:
            if city_point(candidate.strip()):
                return split_endpoint(candidate)[0], endpoint.strip(" ,;")
        # A plain city may be outside the local extract. An address or venue needs a city hint.
        if re.search(r"\d|№|\b(?:ул\.?|улица|переулок|проспект|гимназия|школа|отель|гостиница|вокзал)\b", value, re.I):
            words = clean.split()
            for size in (2, 1):
                if len(words) <= size:
                    continue
                first, last = " ".join(words[:size]), " ".join(words[-size:])
                if city_point(first):
                    return split_endpoint(first)[0], " ".join(words[size:])
                if city_point(last):
                    return split_endpoint(last)[0], " ".join(words[:-size])
            return "", value
        return clean, ""
    center = city_point(clean)
    return next((name for name in _CITIES if city_point(name) == center), clean), ""
