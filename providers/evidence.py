"""Verify extracted fields against the exact search hit before they affect planning."""

import re
from dataclasses import replace
from datetime import date
from decimal import Decimal
from urllib.parse import urlsplit

from .contracts import Availability, HousingType, Provenance
from .imports import normalize_listing
from .tavily import plain_text

MONEY = re.compile(
    r"(?<![\d.,])(\d{1,3}(?:[ \u00a0]\d{3})+|\d{1,7})([.,]\d{1,2})?\s*"
    r"(BYN|USD|EUR|RUB|₽|бел\.?\s*руб\.?|белорусских рублей)(?![\w])", re.I,
)
CAPACITY = re.compile(
    r"(?<!\d)([1-9]\d{0,2})\s*(?:гост\w*|человек\w*|спальн\w*\s+мест\w*)\b|"
    r"(?:гостей|спальных мест|вместимость)\s*[:–-]\s*([1-9]\d{0,2})\b", re.I,
)
NIGHT = re.compile(r"^(?:\s*[/–—-]\s*|\s+за\s+|\s+в\s+)(?:ночь|сутки|night)\b", re.I)
STAY = re.compile(r"^\s+за\s+(?:весь\s+период|проживание|все\s+ночи)\b", re.I)
CATALOG = re.compile(
    r"подборк|каталог|все объявления|найдено\s+\d+|лучши[ех]\s|топ[- ]?\d+|сравнени|"
    r"\b\d+\s+вариант\w*|объявлени[яй]\s+от\s+\d|недорогие\s+квартиры", re.I,
)
HOUSING_WORDS = {
    HousingType.APARTMENT: r"квартир|апартамент|студи[яю]|apartments?",
    HousingType.HOUSE: r"коттедж|усадьб|гостевой дом|дом посуточно",
    HousingType.ROOM: r"комнат[ау]|номер на",
    HousingType.HOTEL: r"отель|гостиниц|hotel",
    HousingType.HOSTEL: r"хостел|hostel",
}
PLACE_WORDS = {
    "музей": r"музе[йя]|галере[яи]", "парк": r"парк|сквер|зоопарк|ботанический сад",
    "театр": r"театр|кинотеатр", "ресторан": r"кафе|ресторан|кофейн",
    "достопримечательность": r"замок|площадь|собор|памятник|усадьба|центр искусств",
}


def _literal(value, text, limit=200):
    cleaned = plain_text(value, limit)
    if cleaned and cleaned.casefold() in text.casefold():
        return cleaned
    return None


def evidenced_date(value, text):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return day if day.isoformat() in text or day.strftime("%d.%m.%Y") in text else None


def _prices(text):
    for match in MONEY.finditer(text):
        amount, fraction, currency = match.groups()
        rest = text[match.end():]
        prefix = text[max(0, match.start() - 60):match.start()]
        per_night = NIGHT.match(rest) or re.search(r"(?:за|в)\s+(?:сутки|ночь)\s*[:–-]?\s*(?:от\s+)?$", prefix, re.I)
        unit = "night" if per_night else "stay" if STAY.match(rest) else None
        currency = "RUB" if currency == "₽" else currency.upper() if currency.isascii() else "BYN"
        yield Decimal("".join(amount.split()) + (fraction or "").replace(",", ".")), currency, unit, match


def location_matches(city, text):
    word = city.casefold().strip().split(",")[0]
    alternatives = {
        "минск": r"минск\w*|minsk", "гродно": r"гродно|гроднен\w*|grodno|hrodna",
        "брест": r"брест\w*|brest", "витебск": r"витебск\w*|vitebsk",
        "гомель": r"гомел\w*|gomel", "могилёв": r"могил[её]в\w*|mogilev",
    }
    return bool(re.search(rf"(?<!\w)(?:{alternatives.get(word, re.escape(word))})(?!\w)", text, re.I))


def _inferred_kind(title, quote, topics):
    if "housing" in topics and any(re.search(pattern, title, re.I) for pattern in HOUSING_WORDS.values()):
        return "housing"
    if "activities" in topics:
        if re.search(r"скидк|акци[яию]|купон", title, re.I):
            return "deal"
        if any(re.search(pattern, title + " " + quote[:80], re.I) for pattern in PLACE_WORDS.values()):
            return "place"
    return None


def _coordinates(row, text):
    lat, lon = row.get("latitude"), row.get("longitude")
    if any(type(value) not in (int, float) for value in (lat, lon)):
        return None, None
    if not (51 <= lat <= 57 and 23 <= lon <= 33):
        return None, None
    pair = rf"(?<![\d.,]){re.escape(str(lat))}\s*[,;]\s*{re.escape(str(lon))}(?![\d.,])"
    return (round(lat, 6), round(lon, 6)) if re.search(pair, text) else (None, None)


def _price_and_capacity(text, quote, row):
    """Keep commercial facts only when the same compact passage supports them."""
    for passage in filter(None, (quote, *re.split(r"\[\.\.\.\]|\s+[|]\s+", text))):
        for amount, currency, unit, price_match in _prices(passage):
            nearby = passage[max(0, price_match.start() - 115):price_match.end() + 115]
            counted = [int(match[1] or match[2]) for match in CAPACITY.finditer(nearby)]
            preceding = passage[max(0, price_match.start() - 24):price_match.start()]
            if re.search(r"(?:сбор|залог|доплат\w*|уборк\w*)\s*[:–-]?\s*$", preceding, re.I):
                continue
            if (quote and passage == quote) or unit:
                # Ambiguous amounts, including nonadjacent prices from a catalog, are display-only.
                if len({(p, c) for p, c, _, _ in _prices(nearby)}) != 1:
                    continue
                count = min(counted, default=None)
                if row.get("capacity") is not None and row["capacity"] != count:
                    count = None
                if row.get("price") is not None and str(amount) != str(row["price"]):
                    try:
                        if amount != Decimal(str(row["price"])):
                            continue
                    except ArithmeticError:
                        continue
                return amount, currency, unit, count, nearby[:240]
    return None, None, None, None, quote


def _availability(criteria, row, quote):
    start = evidenced_date(row.get("availability_from"), quote)
    end = evidenced_date(row.get("availability_to"), quote)
    if start is None or end is None or not start <= criteria.check_in < criteria.check_out <= end:
        return Availability.UNKNOWN, None, None
    status = row.get("availability")
    if status == Availability.UNAVAILABLE and re.search(r"\b(?:занят[аоы]?|недоступ\w*)\s+с\s+\d", quote, re.I):
        return Availability.UNAVAILABLE, start, end
    if status == Availability.AVAILABLE and re.search(r"\b(?:свобод\w*|доступ\w*)\s+с\s+\d", quote, re.I):
        return Availability.AVAILABLE, start, end
    return Availability.UNKNOWN, None, None


def verify_hit(criteria, hit, topics, row):
    # URL, title and timestamps are anchored to Tavily. The model cannot add a hit.
    combined = f"{hit.title} {hit.text}"
    quote = _literal(row.get("quote"), hit.text, 240) or ""
    name = _literal(row.get("title"), combined, 120) or hit.title[:120]
    inferred = _inferred_kind(name, quote, topics)
    url = urlsplit(hit.url)
    is_catalog = CATALOG.search(hit.title) or url.path == "/" or (
        url.hostname == "travel.kufar.by" and not re.fullmatch(r"/vi/[^/]+/\d+/?", url.path)
    )
    kind = inferred if not is_catalog and location_matches(criteria.city, combined) else None
    amount, currency, unit, capacity, price_evidence = _price_and_capacity(hit.text, quote, row)
    quote = quote or price_evidence
    address = _literal(row.get("address"), hit.text)
    if address and not re.search(r"\d|улиц|проспект|переул", address, re.I):
        address = None
    lat, lon = _coordinates(row, quote or hit.text)
    fees = None
    for fee, fee_currency, _, match in _prices(hit.text):
        prefix = hit.text[max(0, match.start() - 24):match.start()]
        if fee_currency == currency and re.search(r"(?:финальн\w+ уборк\w*|разов\w+ сбор)\s*[:–-]?\s*$", prefix, re.I):
            fees = fee
            break
    source = url.hostname
    card = {
        "url": hit.url, "source": source, "title": name, "kind": kind or "reference",
        "address": address, "price": str(amount) if amount is not None else None, "unit": unit,
        "currency": currency, "capacity": capacity, "fees": str(fees) if fees is not None else None,
        "latitude": lat, "longitude": lon, "evidence": quote or None,
        "fetched_at": hit.fetched_at.isoformat(), "published": hit.published,
        "availability": Availability.UNKNOWN, "availability_from": None, "availability_to": None,
    }
    listing, place, deal = None, None, None
    if kind == "housing":
        availability, start, end = _availability(criteria, row, quote)
        card.update(availability=availability, availability_from=start.isoformat() if start else None,
                    availability_to=end.isoformat() if end else None)
        housing_type = next((value for value, pattern in HOUSING_WORDS.items() if re.search(pattern, name, re.I)), None)
        card["housing_type"] = housing_type
        if amount is not None and currency == "BYN" and unit and capacity and housing_type:
            try:
                listing = normalize_listing({
                    "source": "tavily", "source_url": hit.url, "title": name, "type": housing_type,
                    "city": criteria.city, "price": amount, "currency": currency, "price_unit": unit,
                    "capacity": capacity, "address": address, "fees": fees, "price_from": True,
                    "latitude": lat, "longitude": lon,
                }, Provenance.LIVE, hit.fetched_at)
                if availability != Availability.UNKNOWN:
                    listing = replace(listing, availability=availability, availability_from=start,
                                      availability_to=end, availability_checked_at=hit.fetched_at)
            except ValueError:
                pass
    if kind == "place":
        category = next((label for label, pattern in PLACE_WORDS.items() if re.search(pattern, name, re.I)), None)
        if category and len(name.split()) >= 2:
            place = {"name": name, "category": category, "source_url": hit.url, "address": address or "",
                     "latitude": lat, "longitude": lon, "source": "tavily"}
            hours = _literal(row.get("hours"), hit.text, 50)
            if hours and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d\s*[-–]\s*(?:[01]\d|2[0-3]):[0-5]\d", hours):
                opening, closing = re.split(r"\s*[-–]\s*", hours)
                if opening < closing and re.search(r"ежедневно\s*[:–-]?\s*" + re.escape(hours), hit.text, re.I):
                    place.update(open_from=opening, open_until=closing)
            if currency == "BYN" and quote and re.search(r"за\s+(?:всю\s+)?группу", quote, re.I):
                place["cost"] = amount
    if kind == "deal":
        validity = evidenced_date(row.get("valid_until"), quote)
        if validity and re.search(r"(?:до|по)\s+\d", quote, re.I):
            card["valid_until"] = validity.isoformat()
            if validity >= criteria.check_out:
                deal = {"title": name, "source_url": hit.url, "price": amount if currency == "BYN" else None,
                        "valid_until": validity, "terms": quote}
    return card, listing, place, deal
