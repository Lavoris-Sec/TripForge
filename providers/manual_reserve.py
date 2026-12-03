"""Re-check organizer-supplied primary-source notes using the normal evidence parser."""

import hashlib
import json
from dataclasses import replace
from urllib.parse import urlsplit

from django.utils import timezone

from . import evidence
from .address import _address_parts
from .contracts import Availability, Provenance
from .imports import public_url
from .tavily import SearchHit

TOPICS = {"housing": {"housing"}, "place": {"activities"}, "deal": {"activities"}}


def parse_items(text, criteria):
    try:
        rows = json.loads(text)["items"]
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("Введите объект JSON с массивом items.") from None
    if not isinstance(rows, list) or not 1 <= len(rows) <= 12:
        raise ValueError("Допустимо от 1 до 12 записей.")
    records, places, deals, coordinates, rejected = [], [], [], [], []
    now = timezone.now()
    for index, row in enumerate(rows, start=1):
        try:
            kind = row["kind"]
            url = public_url(row["url"])
            host = urlsplit(url).hostname or ""
            if host in {"google.com", "google.by", "g.co", "goo.gl"} or host.endswith(
                (".google.com", ".google.by", ".googleusercontent.com")
            ):
                raise ValueError
            title, quote = row["title"], row["quote"]
            if not isinstance(title, str) or not 1 <= len(title) <= 120 or not isinstance(quote, str) or not 1 <= len(quote) <= 240:
                raise ValueError
            if not evidence.location_matches(criteria.city, quote):
                raise ValueError
            fields = {key: row.get(key) for key in ("address", "hours", "valid_until", "latitude", "longitude")}
            if any(value is not None and not isinstance(value, str) for value in (fields["address"], fields["hours"],
                                                                                    fields["valid_until"])):
                raise ValueError
            if kind == "coordinates":
                address = fields["address"]
                lat, lon = evidence._coordinates(fields, quote)
                if (not address or address.casefold() not in quote.casefold() or lat is None
                        or not all(_address_parts(address, criteria.city))):
                    raise ValueError
                coordinates.append((index, url, address, lat, lon))
                continue
            fields["quote"] = quote
            _, listing, place, deal = evidence.verify_hit(criteria, SearchHit(url, title, quote, now), TOPICS[kind], fields)
            if kind == "housing" and listing:
                records.append(replace(listing, source="manual_reserve", provenance=Provenance.IMPORT, price_from=True,
                                       availability=Availability.UNKNOWN, availability_from=None,
                                       availability_to=None, availability_checked_at=None))
            elif kind == "place" and place:
                places.append({**place, "source": "manual", "external_id": hashlib.sha256(url.encode()).hexdigest()})
            elif kind == "deal" and deal and deal["valid_until"] >= timezone.localdate():
                deals.append(deal)
            else:
                raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError):
            rejected.append(index)
    return records, places, deals, coordinates, rejected
