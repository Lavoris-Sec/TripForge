"""Verify extracted fields against the exact search hit before they affect planning."""

import json
import re
from dataclasses import replace
from datetime import date
from decimal import Decimal
from urllib.parse import urlsplit

from .cities import city_aliases
from .contracts import Availability, HousingType, Provenance
from .imports import normalize_listing
from .names import short_name
from .tavily import plain_text

MONEY = re.compile(
    r"(?<![\d.,])(\d{1,3}(?:[ \u00a0]\d{3})+|\d{1,7})([.,]\d{1,2})?\s*"
    r"(BYN|USD|EUR|RUB|₽|бел\.?\s*руб\.?|белорусских рублей)(?![\w])", re.I,
)
CAPACITY = re.compile(
    r"(?<!\d)(?<!\d )([1-9]\d{0,2})\s*(?:гост\w*|человек\w*|guests?|people|persons?)\b|"
    r"(?:гостей|вместимость|maximum occupancy)\s*[:–-]\s*([1-9]\d{0,2})\b", re.I,
)
GUEST_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "одного": 1, "двух": 2, "трех": 3, "трёх": 3, "четырех": 4, "четырёх": 4, "пяти": 5, "шести": 6,
}
EN_GUESTS = "one|two|three|four|five|six|seven|eight|nine|ten"
RU_GUESTS = "одного|двух|тр[её]х|четыр[её]х|пяти|шести"
WRITTEN_CAPACITY = (
    re.compile(rf"\b(?:designed for|can accommodate|accommodates?|sleeps)\s+"
               rf"(?:(?:{EN_GUESTS})\s+(?:or|to)\s+)?({EN_GUESTS})\s+(?:guests?|people|persons?)\b", re.I),
    re.compile(rf"\b(?:рассчитан[ао]?\s+на\s+проживание|возможно\s+размещение)\s+"
               rf"(?:(?:{RU_GUESTS})\s*[-–]\s*)?({RU_GUESTS})\s+человек\b", re.I),
)
NIGHT = re.compile(r"^(?:\s*[/–—-]\s*|\s+(?:за|в|per)\s+)(?:1\s+)?(?:ночь|сутки|night)\b", re.I)
STAY = re.compile(r"^\s+за\s+(?:весь\s+период|проживание|все\s+ночи)\b", re.I)
CATALOG = re.compile(
    r"подборк|каталог|все объявления|найдено\s+\d+|лучши[ех]\s|топ[- ]?\d+|сравнени|"
    r"\b\d+\s+вариант\w*|объявлени[яй]\s+от\s+\d|недорогие\s+квартиры", re.I,
)
HOUSING_WORDS = {
    HousingType.APARTMENT: r"квартир|апартамент|студи[яю]|\b(?:apartments?|studio)\b",
    HousingType.HOUSE: r"коттедж|усадьб|гостевой дом|дом посуточно|\b(?:cottages?|guesthouses?)\b",
    HousingType.ROOM: r"комнат[ау]|номер на|\brooms?\b",
    HousingType.HOTEL: r"отель|гостиниц|hotel",
    HousingType.HOSTEL: r"хостел|hostel",
}
PLACE_WORDS = {
    "музей": r"музе[йя]|галере[яи]", "парк": r"парк|сквер|зоопарк|ботанический сад",
    "театр": r"театр|кинотеатр", "ресторан": r"кафе|ресторан|кофейн",
    "достопримечательность": r"замок|площадь|собор|памятник|усадьба|центр искусств",
}
ADDRESS = re.compile(
    r"\b(?:ул(?:ица|\.)|вул(?:іца|\.)|проспект|праспект|пр-т|переулок|завулак|пер\.)"
    r"\s+[\w .-]{2,45},?\s+\d{1,4}[\w/.-]*",
    re.I,
)
ADDRESS_SUFFIX = re.compile(r"\b(?:[А-ЯЁA-Z][а-яёa-z-]+\s+){1,3}(?:улица|ул\.|проспект|переулок),?\s+\d{1,4}[\w/.-]*")
ADDRESS_DETAIL = re.compile(r"(?:[,\s]+(?:корпус|корп\.?|к\.)\s*\d+[а-яa-z]?)?"
                            r"(?:[,\s]+(?:кв(?:артира)?\.?|кватэра)\s*\d+[а-яa-z]?)?", re.I)
RATE_CAPACITY = re.compile(r"(?:включает проживание|цена (?:за|для))\s+(?:не более\s+|до\s+)?(\d{1,3})\s+гост\w*", re.I)
MAX_CAPACITY = re.compile(r"(?:максимум|до)\s+(?:гостей\s*[:–-]?\s*(\d{1,3})|(\d{1,3})\s+гост\w*)", re.I)
SLEEPING_PLACES = re.compile(r"(\d{1,3})\s+спальных\s+мест\b|спальных\s+мест\s*[:–-]\s*(\d{1,3})\b", re.I)
GUEST_SUPPLEMENT = re.compile(r"^\W*(?:за\s+(?:1\s+)?(?:сутки|ночь)\s*)?доплата\s+за\s+каждого"
                              r"\s+дополнительного\s+гостя\s+свыше\s+(\d{1,3})\b", re.I)
SUGGESTIONS = re.compile(r"\b(?:похожие (?:объявления|объекты)|вам также понравится|другие предложения)\b", re.I)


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


def _deal_end(text):
    phrases = {}
    for match in re.finditer(r"\b(?:акция|предложение|скидка|купон)\s+(?:действ\w+\s+)?"
                             r"(?:с\s+(?:\d{2}\.\d{2}\.\d{4}|\d{4}-\d{2}-\d{2})\s+)?(?:до|по)\s+"
                             r"(\d{2}\.\d{2}\.\d{4}|\d{4}-\d{2}-\d{2})(?!\d)", text, re.I):
        raw = match[1]
        value = "-".join(reversed(raw.split("."))) if "." in raw else raw
        validity = evidenced_date(value, match[0])
        if validity:
            phrases[validity] = match[0]
    return next(iter(phrases.items())) if len(phrases) == 1 else (None, "")


def _deal_start(text):
    match = re.search(r"\b(?:акция|предложение|скидка|купон)\s+(?:действ\w+\s+)?с\s+"
                      r"(\d{2}\.\d{2}\.\d{4}|\d{4}-\d{2}-\d{2})(?!\d)", text, re.I)
    if not match:
        return None
    raw = match[1]
    return evidenced_date("-".join(reversed(raw.split("."))) if "." in raw else raw, match[0])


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
    word = city.casefold().strip().split(",")[0].replace("і", "и")
    alternatives = {
        "минск": r"минск\w*|minsk", "гродно": r"гродн[оа]|гроднен\w*|grodno|hrodna",
        "брест": r"бр[еэ]ст\w*|brest", "витебск": r"ви[тц]ебск\w*|vitebsk",
        "гомель": r"гомел\w*|gomel", "могилёв": r"могил[её]в\w*|магилеў|mogilev",
    }
    aliases = [re.escape(value.replace("і", "и")) for value in city_aliases(city.casefold().strip().split(",")[0])]
    patterns = "|".join([alternatives.get(word, re.escape(word)), *aliases])
    return bool(re.search(rf"(?<!\w)(?:{patterns})(?!\w)", text.casefold().replace("і", "и")))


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


def is_catalog(hit):
    url = urlsplit(hit.url)
    if url.hostname == "travel.kufar.by":
        return not re.fullmatch(r"/vi/[^/]+/\d+/?", url.path)
    if (url.hostname or "").endswith(".sutochno.ru"):
        return not bool(re.fullmatch(r"/(?:[^/]+/)?\d+/?", url.path))
    if url.hostname == "realt.by" and "flat-for-day" in url.path:
        return not bool(re.search(r"/object/\d+/?$", url.path))
    if url.hostname == "kvartirka.com":
        return not bool(re.fullmatch(r"/residence/\d+/?", url.path))
    if re.search(r"/(?:maps|listing-category|area|location|deshevo|ulica-[^/]+)(?:/|$)", url.path, re.I):
        return True
    if (re.match(r"(?:снять|аренда|квартиры|апартаменты)\s", hit.title, re.I)
            and not re.search(r"/\d{4,}/?$", url.path)):
        return True
    return bool(CATALOG.search(hit.title) or url.path == "/")


def _capacity_facts(text):
    for match in CAPACITY.finditer(text):
        number = int(match[1] or match[2])
        prefix = text[max(0, match.start() - 40):match.start()]
        if re.search(r"(?:отзыв\w*|оценок|принимал[аи]?|побывал[аи]?|на основе|"
                     r"rated by|reviews? (?:by|from)|booked by|visited by|based on)\s*[:–-]?\s*$", prefix, re.I):
            continue
        if number <= 30 or match[2] or "спальн" in match[0].casefold():
            yield number, match[0]
    for pattern in WRITTEN_CAPACITY:
        for match in pattern.finditer(text):
            yield GUEST_WORDS[match[1].casefold()], match[0]


def _entity_metadata(text, city):
    """Read only explicit JSON-LD blocks supplied by the search provider."""
    for block in re.findall(r"JSON-LD\s+(.*?)\s+JSON-LD-END", text, re.S)[:5]:
        try:
            data = json.loads(block)
        except (ValueError, RecursionError):
            continue
        candidates = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        if not isinstance(candidates, list):
            continue
        for item in candidates[:20]:
            if not isinstance(item, dict) or item.get("@type") not in ("Apartment", "Accommodation", "VacationRental"):
                continue
            contained = item.get("containsPlace")
            room = contained if isinstance(contained, dict) else item
            address = item.get("address") or room.get("address")
            if (not isinstance(address, dict) or not isinstance(address.get("streetAddress"), str)
                    or not address["streetAddress"].strip()
                    or not location_matches(city, str(address.get("addressLocality", "")))):
                continue
            geo = item.get("geo") or room.get("geo") or {}
            try:
                coordinates = (float(geo["latitude"]), float(geo["longitude"]))
                if not 51 <= coordinates[0] <= 57 or not 23 <= coordinates[1] <= 33:
                    coordinates = (None, None)
            except (KeyError, TypeError, ValueError):
                coordinates = (None, None)
            occupancy = room.get("occupancy")
            capacity = occupancy.get("value") if isinstance(occupancy, dict) else None
            if type(capacity) is not int or not 1 <= capacity <= 1000:
                capacity = None
            return address.get("streetAddress"), capacity, coordinates
    return None, None, (None, None)


def _price_and_capacity(text, quote, row):
    """Keep commercial facts only when the same compact passage supports them."""
    for passage in filter(None, (quote, *re.split(r"\[\.\.\.\]|\s+[|]\s+", text))):
        for amount, currency, unit, price_match in _prices(passage):
            nearby = passage[max(0, price_match.start() - 115):price_match.end() + 115]
            counted = [count for count, _ in _capacity_facts(nearby)]
            preceding = passage[max(0, price_match.start() - 24):price_match.start()]
            following = passage[price_match.end():price_match.end() + 150]
            if re.search(r"(?:сбор|залог|доплат\w*|уборк\w*)\s*[:–-]?\s*$", preceding, re.I):
                continue
            if GUEST_SUPPLEMENT.match(following) or re.match(r"^\W*плата за уборку", following, re.I):
                continue
            if (quote and passage == quote) or unit:
                # Ambiguous amounts, including nonadjacent prices from a catalog, are display-only.
                next_price = MONEY.search(following)
                price_terms = following[:next_price.start()] if next_price else following
                if len({(p, c) for p, c, _, _ in _prices(nearby)}) != 1 and not RATE_CAPACITY.search(price_terms):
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


def _verified_commercial_facts(text, quotes, row, direct):
    amount, currency, unit, capacity, price_evidence = _price_and_capacity(
        text, quotes["price"] or quotes["general"], row,
    )
    if direct:
        # A listing page can list occupancy in amenities and the single-unit price elsewhere.
        amount, currency, unit, nearby_capacity, price_evidence = _price_and_capacity(
            text, quotes["price"] or quotes["general"], {},
        )
        if amount is not None and not unit:
            for value, code, period, match in _prices(text):
                if value == amount and code == currency and period:
                    unit = period
                    price_evidence = text[max(0, match.start() - 48):match.end() + 55]
                    break
        unit_matches = {(value, code, period) for value, code, period, _ in _prices(quotes["unit"]) if period}
        unit = unit or next((period for value, code, period in unit_matches if value == amount and code == currency), None)
        count_text = quotes["capacity"] or text
        observed = {count for count, _ in _capacity_facts(count_text)}
        rate_limits = [int(value) for value in RATE_CAPACITY.findall(text)]
        if rate_limits:
            capacity = min(rate_limits)
        elif len(observed) == 1:
            capacity = observed.pop()
        else:
            capacity = nearby_capacity
        if amount is None:
            isolated = list(_prices(quotes["price"] or text))
            if len(isolated) == 1:
                candidate, code, _, match = isolated[0]
                fragment = (quotes["price"] or text)[max(0, match.start() - 55):match.end() + 40]
                if re.search(r"цена|стоимость|тариф|итого", fragment, re.I) and not re.search(
                    r"залог|сбор|уборк|доплат", fragment, re.I,
                ):
                    amount, currency, price_evidence = candidate, code, fragment
    return amount, currency, unit, capacity, price_evidence


def _supplement(text, currency, unit, included):
    """Keep the per-person surcharge in the same currency and period as the base."""
    for amount, code, period, match in _prices(text):
        condition = GUEST_SUPPLEMENT.match(text[match.end():])
        if code == currency and period == unit and condition and int(condition[1]) == included:
            excerpt = text[match.start():match.end() + condition.end()][:240]
            return amount, excerpt
    return None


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


def verify_hit(criteria, hit, topics, row, *, rub_rate=None):
    # URL, title and timestamps come from the retrieval adapter. The model cannot add a hit.
    combined = f"{hit.title} {hit.text}"
    text = " [...] ".join(SUGGESTIONS.split(part, maxsplit=1)[0] for part in hit.text.split(" [...] "))
    quotes = {field: _literal(row.get(f"{field}_quote"), text, 240) or ""
              for field in ("price", "capacity", "unit", "address", "availability")}
    quote = _literal(row.get("quote"), text, 240) or ""
    quotes["general"] = quote
    name = _literal(row.get("title"), combined, 120) or hit.title[:120]
    inferred = _inferred_kind(name, quote, topics)
    url = urlsplit(hit.url)
    kind = inferred if not is_catalog(hit) and location_matches(criteria.city, combined) else None
    direct = kind == "housing" and (
        bool(re.search(r"/\d{4,}/?$", url.path)) or bool(quotes["address"] and quotes["capacity"])
    )
    amount, currency, unit, capacity, price_evidence = _verified_commercial_facts(text, quotes, row, direct)
    quote = quote or price_evidence
    address = _literal(row.get("address"), quotes["address"] or text)
    if address and not re.search(r"\d|улиц|проспект|переул", address, re.I):
        address = None
    if not address and kind == "housing" and direct:
        for fragment in (hit.title, text):
            match = ADDRESS.search(fragment) or ADDRESS_SUFFIX.search(fragment)
            if match:
                details = ADDRESS_DETAIL.match(fragment, match.end())
                address = fragment[match.start():details.end()].rstrip(".,")
                break
    lat, lon = _coordinates(row, text)
    if kind == "housing" and not address:
        lat, lon = None, None
    coordinate_source = "источник" if lat is not None else None
    maximum = sleeping = included = extra = None
    if kind == "housing":
        street, occupancy, coordinates = _entity_metadata(text, criteria.city)
        address = address or plain_text(street, 200) or None
        capacity = capacity or occupancy
        maxima = {int(a or b) for a, b in MAX_CAPACITY.findall(RATE_CAPACITY.sub("", text))}
        beds = {int(a or b) for a, b in SLEEPING_PLACES.findall(text)}
        limits = {int(value) for value in RATE_CAPACITY.findall(text)}
        maximum = next(iter(maxima)) if len(maxima) == 1 else occupancy
        sleeping = next(iter(beds)) if len(beds) == 1 else None
        included = next(iter(limits)) if len(limits) == 1 else None
        if maximum and included is None and not limits:
            capacity = maximum
        if limits:
            capacity = min(limits)
        if maximum and capacity:
            capacity = min(maximum, capacity)
        if lat is None and coordinates[0] is not None:
            lat, lon = coordinates
            coordinate_source = "JSON-LD"
    fees = None
    for fee, fee_currency, _, match in _prices(text):
        prefix = text[max(0, match.start() - 24):match.start()]
        following = text[match.end():match.end() + 30]
        if fee_currency == currency and (re.search(r"(?:финальн\w+ уборк\w*|разов\w+ сбор)\s*[:–-]?\s*$", prefix, re.I)
                                         or re.match(r"^\W*плата за уборку", following, re.I)):
            fees = fee
            break
    source = url.hostname
    card = {
        "url": hit.url, "source": source, "title": name, "kind": kind or "reference",
        "retrieval": hit.provider, "enrichment": hit.enrichment,
        "address": address, "price": str(amount) if amount is not None else None, "unit": unit,
        "currency": currency, "capacity": capacity, "fees": str(fees) if fees is not None else None,
        "max_guests": maximum, "sleeping_places": sleeping, "included_guests": included,
        "latitude": lat, "longitude": lon, "evidence": quote or None,
        "facts": {**{field: snippet for field, snippet in quotes.items() if snippet and field != "general"},
                  **({"price": price_evidence} if price_evidence and not quotes["price"] else {})},
        "coordinate_source": coordinate_source,
        "fetched_at": hit.fetched_at.isoformat(), "published": hit.published,
        "availability": Availability.UNKNOWN, "availability_from": None, "availability_to": None,
    }
    listing, place, deal = None, None, None
    if kind == "housing":
        district = re.search(r"\b[А-ЯЁ][а-яё-]+\s+район\b", f"{hit.title} {address or ''} {text[:600]}")
        if district:
            card["district"] = district[0]
        availability, start, end = _availability(criteria, row, quotes["availability"] or quote)
        card.update(availability=availability, availability_from=start.isoformat() if start else None,
                    availability_to=end.isoformat() if end else None)
        housing_type = next((value for value, pattern in HOUSING_WORDS.items() if re.search(pattern, name, re.I)), None)
        card["housing_type"] = housing_type
        if unit and price_evidence and not card["facts"].get("unit"):
            card["facts"]["unit"] = price_evidence
        if capacity and not card["facts"].get("capacity"):
            fact = next((value for count, value in _capacity_facts(text) if count == capacity), None)
            if fact:
                card["facts"]["capacity"] = fact
        if address and not card["facts"].get("address"):
            card["facts"]["address"] = address
        date_price = unit != "stay" or (
            evidenced_date(criteria.check_in.isoformat(), price_evidence or "")
            and evidenced_date(criteria.check_out.isoformat(), price_evidence or "")
        )
        if re.search(r"при заселении сегодня|только сегодня|горящ\w+ предложени\w*.*сегодня",
                     price_evidence or "", re.I):
            date_price = False
        confirmed_price = bool(date_price and availability == Availability.AVAILABLE and fees is not None
                               and evidenced_date(criteria.check_in.isoformat(), price_evidence or "")
                               and evidenced_date(criteria.check_out.isoformat(), price_evidence or "")
                               and not re.search(r"\bот\s+\d", price_evidence or "", re.I))
        card["verified_price"] = confirmed_price
        supplement = _supplement(text, currency, unit, included) if direct and unit and maximum and included else None
        calculated_price = amount
        if supplement and amount is not None:
            extra, fragment = supplement
            capacity = maximum
            charged_extra = extra * max(0, min(criteria.guests, capacity) - included)
            card.update(capacity=capacity, group_price=str(amount + charged_extra),
                        guest_supplement=str(charged_extra), extra_guest_price=str(extra))
            card["facts"]["guest_supplement"] = fragment
        if rub_rate and currency == "RUB" and calculated_price is not None:
            calculated_price = (calculated_price * rub_rate).quantize(Decimal("0.01"))
            fees = (fees * rub_rate).quantize(Decimal("0.01")) if fees is not None else None
            extra = (extra * rub_rate).quantize(Decimal("0.01")) if extra is not None else None
            card["price_byn"] = str(calculated_price)
            card["rub_rate"] = str(rub_rate)
            confirmed_price = False
            card["verified_price"] = False
        in_byn = currency == "BYN" or currency == "RUB" and "price_byn" in card
        missing = []
        if amount is None:
            missing.append("цена")
        if currency and not in_byn:
            missing.append("тариф в BYN")
        if not unit:
            missing.append("период оплаты")
        elif not date_price:
            missing.append("тариф для выбранных дат")
        if not capacity:
            missing.append("вместимость")
        if not address:
            missing.append("адрес")
        if fees is None:
            missing.append("сборы")
        if lat is None:
            missing.append("точные координаты для расчёта расстояния")
        if availability == Availability.UNKNOWN:
            missing.append("доступность на даты")
        card["missing"] = missing
        card["classification"] = "reference"
        if amount is not None and in_byn and unit and date_price and capacity and housing_type:
            try:
                listing = normalize_listing({
                    "source": hit.provider, "source_url": hit.url, "title": name, "type": housing_type,
                    "city": criteria.city, "price": calculated_price, "currency": "BYN", "price_unit": unit,
                    "capacity": capacity, "address": address, "fees": fees, "price_from": not confirmed_price,
                    "latitude": lat, "longitude": lon,
                }, Provenance.LIVE, hit.fetched_at)
                listing = replace(listing, max_guests=maximum, sleeping_places=sleeping,
                                  included_guests=included, extra_guest_price=extra,
                                  coordinate_source=hit.provider if lat is not None else "",
                                  coordinate_precision="published" if lat is not None else "")
                if availability != Availability.UNKNOWN:
                    listing = replace(listing, availability=availability, availability_from=start,
                                      availability_to=end, availability_checked_at=hit.fetched_at)
                if availability != Availability.UNAVAILABLE:
                    card["classification"] = "confirmed" if confirmed_price else "preliminary"
            except ValueError:
                pass
    if kind == "place":
        category = next((label for label, pattern in PLACE_WORDS.items() if re.search(pattern, name, re.I)), None)
        if category and len(name.split()) >= 2:
            place = {"name": short_name(name, 100), "category": category, "source_url": hit.url, "address": address or "",
                     "latitude": lat, "longitude": lon, "source": hit.provider}
            hours = _literal(row.get("hours"), hit.text, 50)
            if hours and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d\s*[-–]\s*(?:[01]\d|2[0-3]):[0-5]\d", hours):
                opening, closing = re.split(r"\s*[-–]\s*", hours)
                if opening < closing and re.search(r"ежедневно\s*[:–-]?\s*" + re.escape(hours), hit.text, re.I):
                    place.update(open_from=opening, open_until=closing)
            if currency == "BYN" and quote and re.search(r"за\s+(?:всю\s+)?группу", quote, re.I):
                place["cost"] = amount
    if kind == "deal":
        if row.get("valid_until"):
            validity = evidenced_date(row.get("valid_until"), quote)
            literal_terms = quote if re.search(r"(?:до|по)\s+\d", quote, re.I) else ""
        else:
            validity, literal_terms = _deal_end(text)
        if validity and literal_terms:
            card["valid_until"] = validity.isoformat()
            valid_from = _deal_start(text)
            if validity >= criteria.check_out and (valid_from is None or valid_from <= criteria.check_in):
                deal = {"title": short_name(name, 100), "source_url": hit.url, "price": amount if currency == "BYN" else None,
                        "valid_from": valid_from, "valid_until": validity, "terms": literal_terms}
    if hit.provider != "tavily" or hit.enrichment:
        # Additional providers supply evidence to validate facts during this run.
        # Retain derived fields and publisher links instead of their excerpts.
        card.update(evidence=None, facts=dict.fromkeys(card["facts"], "Проверено по источнику"))
        if deal:
            deal["terms"] = ""
    return card, listing, place, deal
