"""Re-check organizer-supplied primary-source notes using the normal evidence parser."""

import hashlib
import json
import re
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
    wrapper = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", text.strip(), re.DOTALL | re.IGNORECASE)
    if wrapper:
        text = wrapper[1]
    try:
        rows = json.loads(text)["items"]
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("Введите объект JSON с массивом items.") from None
    if not isinstance(rows, list) or not 1 <= len(rows) <= 12:
        raise ValueError("Допустимо от 1 до 12 записей.")
    records, places, deals, coordinates, references, rejected = [], [], [], [], [], []
    now = timezone.now()
    for index, row in enumerate(rows, start=1):
        try:
            if not isinstance(row, dict):
                raise ValueError("ожидается объект JSON")
            kind = row.get("kind")
            if not isinstance(kind, str) or (kind != "coordinates" and kind not in TOPICS):
                raise ValueError("неизвестный тип записи")
            supplied_url = row.get("url")
            if not isinstance(supplied_url, str):
                raise ValueError("нет ссылки на первоисточник")
            url = public_url(supplied_url)
            host = urlsplit(url).hostname or ""
            if host in {"google.com", "google.by", "g.co", "goo.gl"} or host.endswith(
                (".google.com", ".google.by", ".googleusercontent.com")
            ):
                raise ValueError("нужна ссылка на сам источник, а не на поиск Google")
            title, quote = row.get("title"), row.get("quote")
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= 120:
                raise ValueError("нужно название длиной до 120 символов")
            if not isinstance(quote, str) or not 1 <= len(quote.strip()) <= 240:
                raise ValueError("нужен фрагмент первоисточника длиной до 240 символов")
            if not evidence.location_matches(criteria.city, quote):
                raise ValueError(f"во фрагменте нет названия города «{criteria.city}»")
            fields = {key: row.get(key) for key in ("address", "hours", "valid_until", "latitude", "longitude")}
            if any(value is not None and not isinstance(value, str) for value in (fields["address"], fields["hours"],
                                                                                    fields["valid_until"])):
                raise ValueError("адрес, часы и срок скидки должны быть строками или null")
            if kind == "coordinates":
                address = fields["address"]
                lat, lon = evidence._coordinates(fields, quote)
                if (not address or address.casefold() not in quote.casefold() or lat is None
                        or not all(_address_parts(address, criteria.city))):
                    raise ValueError("фрагмент не подтверждает точный адрес и обе координаты")
                coordinates.append((index, url, address, lat, lon))
                continue
            fields["quote"] = quote
            hit = SearchHit(url, title, quote, now)
            card, listing, place, deal = evidence.verify_hit(criteria, hit, TOPICS[kind], fields)
            if kind == "housing" and listing:
                records.append(replace(listing, source="manual_reserve", provenance=Provenance.IMPORT, price_from=True,
                                       availability=Availability.UNKNOWN, availability_from=None,
                                       availability_to=None, availability_checked_at=None))
            elif kind == "housing":
                if evidence.is_catalog(hit):
                    reason = "для расчёта нужна карточка отдельного объекта"
                elif card["kind"] != "housing":
                    reason = "название не указывает тип жилья"
                else:
                    observed_capacity = {number for number, _ in evidence._capacity_facts(quote)}
                    missing = [field for field in card["missing"] if field in {
                        "цена", "тариф в BYN", "период оплаты", "тариф для выбранных дат", "вместимость",
                    } and (field != "вместимость" or len(observed_capacity) != 1)]
                    reason = f"для расчёта не хватает: {', '.join(missing)}" if missing else "тариф не прошёл проверку"
                references.append((index, url, reason))
            elif kind == "place" and place:
                places.append({**place, "source": "manual", "external_id": hashlib.sha256(url.encode()).hexdigest()})
            elif kind == "deal" and deal and deal["valid_until"] >= timezone.localdate():
                deals.append(deal)
            else:
                reason = "не удалось подтвердить место" if kind == "place" else "срок действия скидки не подтверждён"
                raise ValueError(reason)
        except ValueError as error:
            rejected.append((index, str(error)))
    return records, places, deals, coordinates, references, rejected
