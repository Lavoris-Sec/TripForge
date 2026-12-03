"""Use search and extraction to supplement the existing trip pipeline."""

import hashlib
import re
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError

from accommodations.engine import select_plans
from providers import evidence, gemini, prompts, tavily
from providers.address import AddressResolver
from providers.contracts import Availability, Diagnostic, PriceUnit, SearchResult
from providers.exchange import rub_rate

HOUSING_DOMAINS = ("travel.kufar.by", "realt.by", "nochy.by", "posutki.by", "sutochno.ru", "kvartirka.com")
GEMINI_BATCH = 4
NUMERIC_HINTS = {
    "planned_guests": (r"(?:нас|гостей|участников|человек)\s*[:=]?\s*(\d+)",
                       r"(\d+)\s*(?:гост\w*|участник\w*|человек\w*)"),
    "budget": (r"(?:общий бюджет|бюджет группы|всего|бюджет поездки)\s*[:=]?\s*(\d+(?:[.,]\d+)?)",
               r"(\d+(?:[.,]\d+)?)\s*(?:byn|бел\.?\s*руб\.?|руб\.?|р\.?)?\s*(?:на всю группу|на человека|на всех)"),
    "housing_budget": (r"(?:бюджет (?:на )?жиль[еёя]|на жиль[её])\s*[:=]?\s*(\d+(?:[.,]\d+)?)",
                       r"(\d+(?:[.,]\d+)?)\s*(?:byn|бел\.?\s*руб\.?|руб\.?|р\.?)?\s*на жиль[её]"),
    "max_distance_m": (r"(?:до|максимум|не более)\s*(\d+)\s*(?:метр\w*|м\b)",
                       r"(\d+)\s*(?:метр\w*|м\b)\s*между"),
}


@dataclass(frozen=True)
class Discoveries:
    housing: SearchResult
    places: tuple = ()
    deals: tuple = ()
    cards: tuple = ()
    stats: dict = field(default_factory=dict)


def _queries(trip):
    destination = " ".join(re.findall(r"[^\W\d]+(?:-[^\W\d]+)*", trip.destination))[:100]
    interests = " ".join(word for word in re.findall(r"[\w-]+", trip.interests)
                         if not any(character.isdigit() for character in word))[:110]
    dates = f"{trip.start_date:%d.%m.%Y} — {trip.end_date:%d.%m.%Y}"
    sizes = range(max(1, trip.planned_guests - 3), trip.planned_guests + 1)
    alternatives = " OR ".join(f'"{size} {"гостя" if 2 <= size <= 4 else "гостей"}"' for size in sizes)
    housing = f"{destination} Беларусь посуточно квартира отдельное объявление цена за сутки и вместимость"
    focused = f'{destination} отдельное объявление квартира посуточно "за сутки" "улица" ({alternatives})'
    dated = f"{destination} квартира снять на даты {dates} заезд выезд {trip.planned_guests} гостей актуальный тариф"
    split = f"{destination} апартаменты посуточно ({alternatives}) стоимость за ночь адрес и спальные места"
    leisure = f"{destination} Беларусь {interests} музеи парки кафе часы работы цены и акции {dates}"
    return (
        ("housing", housing, (), False),
        ("activities", leisure, ("slivki.by", "museum.by", "relax.by"), True),
        ("housing", focused, HOUSING_DOMAINS, True),
        ("housing", dated, (), False),
        ("housing", split, HOUSING_DOMAINS, True),
    )


def _selection(trip, criteria, records):
    return select_plans(list(records), criteria, budget=trip.housing_budget, radius_m=trip.max_distance_m,
                        housing_types=tuple(trip.housing_types), max_objects=settings.TRIPFORGE_MAX_LODGINGS)


def _inspect(criteria, hits, proposed, locator, rate):
    listings, places, deals, cards = [], [], [], []
    for key, (hit, topics) in hits.items():
        card, listing, place, deal = evidence.verify_hit(criteria, hit, topics, proposed.get(key, {}), rub_rate=rate)
        if listing:
            if listing.availability != Availability.UNAVAILABLE:
                listing, source = locator.resolve(listing)
                if source:
                    card.update(latitude=float(listing.latitude), longitude=float(listing.longitude), coordinate_source=source)
                    card["missing"].remove("точные координаты для расчёта расстояния")
            listings.append(listing)
        cards.append(card)
        if place:
            place["external_id"] = hashlib.sha256(key.encode()).hexdigest()
            places.append(place)
        if deal:
            deals.append(deal)
    return listings, places, deals, cards


def _refinement(cards, city):
    candidate = next((card for card in cards if card["kind"] == "housing" and card.get("missing")
                      and (card.get("address") or card.get("price") or card.get("capacity"))), None)
    if candidate is not None:
        # Keep names and addresses as plain keywords and use the exact publisher as a preference.
        subject = " ".join(re.findall(r"[\w-]+", candidate["address"] or candidate["title"]))[:110]
        return "housing", f"{city} {subject} цена за ночь вместимость адрес", (candidate["source"],), True
    return None


def _report(trip, criteria, usage, cards, listings, plans):
    in_plan = {item.source_url for plan in plans for item in plan.listings}
    by_url = {listing.source_url: listing for listing in listings}
    lodging = [card for card in cards if card["kind"] == "housing"]
    for card in lodging:
        if card["url"] in in_plan:
            card["used_in_plan"] = True
            continue
        listing = by_url.get(card["url"])
        if card["availability"] == Availability.UNAVAILABLE:
            reason = "Источник указал недоступность на выбранные даты."
        elif not listing:
            reason = "Для расчёта не хватает подтверждённой цены в BYN, периода оплаты или вместимости."
        elif trip.housing_types and listing.type not in trip.housing_types:
            reason = "Тип жилья не входит в параметры поездки."
        elif listing.price * ((criteria.check_out - criteria.check_in).days if listing.price_unit == PriceUnit.NIGHT else 1) + (
            listing.fees or Decimal(0)
        ) > trip.housing_budget:
            reason = "Стоимость одного объекта превышает бюджет жилья."
        elif listing.capacity < criteria.guests and listing.latitude is None:
            reason = "Нужны дополнительные квартиры, а расстояние до этого объекта проверить невозможно."
        else:
            reason = "Объект не вошёл в найденные сочетания по вместимости, цене и расстоянию."
        card["exclusion"] = reason
    return {
        **asdict(usage), "unique_listings": len(lodging), "priced": sum(card["price"] is not None for card in lodging),
        "capacity_known": sum(card["capacity"] is not None for card in lodging),
        "located": sum(card["latitude"] is not None for card in lodging),
        "eligible": sum(listing.availability != Availability.UNAVAILABLE for listing in listings),
        "combinations": len(plans),
    }


def discover(trip, criteria, *, locator=None, continuation=False):
    if not settings.TRIPFORGE_INTELLIGENCE_ENABLED:
        return Discoveries(SearchResult())
    if not settings.TAVILY_API_KEY:
        return Discoveries(SearchResult(diagnostics=(Diagnostic("Tavily", "disabled", "Ключ Tavily не настроен."),)))
    locator = locator or AddressResolver()
    hits, diagnostics = {}, []
    usage = tavily.Usage()
    extracted_ids = set()
    rate = None
    rate_checked = False
    blocked = False

    def unpack():
        nonlocal rate, rate_checked
        if not rate_checked and any(
            "housing" in topics and re.search(r"₽|\bRUB\b", hit.text) for hit, topics in hits.values()
        ):
            rate, rate_checked = rub_rate(), True
        return _inspect(criteria, hits, {}, locator, rate)

    def query(step, depth="basic"):
        nonlocal blocked
        if blocked:
            return
        topic, request, domains, prefer = step
        try:
            found = tavily.search(trip.pk, request, domains=domains, prefer_domains=prefer,
                                  depth=depth, usage=usage, max_results=6 if topic == "activities" else 10)
        except tavily.SearchUnavailable as error:
            diagnostics.append(Diagnostic("Tavily", "unavailable", str(error)))
            blocked = error.stop
            return
        for hit in found:
            key = tavily.listing_identity(hit.url)
            previous, topics = hits.get(key, (hit, set()))
            if len(hit.text) > len(previous.text):
                previous = hit
            hits[key] = (previous, topics | {topic})

    def enrich(cards):
        nonlocal blocked
        if blocked:
            return
        addresses = {card["url"]: card for card in cards}
        candidates = [
            (key, hit) for key, (hit, topics) in hits.items()
            if "housing" in topics and key not in extracted_ids and not evidence.is_catalog(hit)
            and addresses[hit.url].get("classification") != "confirmed"
        ]
        candidates.sort(key=lambda pair: (
            not bool(re.search(r"/\d{4,}/?$", pair[1].url.split("?")[0])),
            addresses[pair[1].url]["price"] is None, addresses[pair[1].url]["capacity"] is None,
        ))
        targets = candidates[:5]
        if not targets:
            return
        try:
            found = tavily.extract(trip.pk, tuple(hit for _, hit in targets), usage=usage)
        except tavily.SearchUnavailable as error:
            diagnostics.append(Diagnostic("Tavily", "unavailable", str(error)))
            blocked = error.stop
            return
        extracted_ids.update(key for key, _ in targets)
        for hit in found:
            key = tavily.listing_identity(hit.url)
            hits[key] = (hit, hits[key][1])

    primary, leisure, focused, dated, capacity = _queries(trip)
    query(primary)
    query(leisure)
    records, _, _, cards = unpack()
    if not _selection(trip, criteria, records).plans:
        query(focused)
        records, _, _, cards = unpack()
    if not _selection(trip, criteria, records).plans:
        query(dated)
        query(capacity)
        records, _, _, cards = unpack()
        enrich(cards)
        records, _, _, cards = unpack()
    if not _selection(trip, criteria, records).plans:
        refinement = _refinement(cards, criteria.city)
        if refinement:
            query(refinement)
        records, _, _, cards = unpack()
        if not _selection(trip, criteria, records).plans:
            if continuation:
                enrich(cards)
            else:
                query(("housing", f"{capacity[1]} отдельные карточки с адресом", HOUSING_DOMAINS, True),
                      depth="advanced")
            records, _, _, cards = unpack()
    if not hits:
        return Discoveries(SearchResult(diagnostics=tuple(diagnostics) or (
            Diagnostic("Tavily", "empty", "Поиск не вернул ссылок."),)),
            stats=_report(trip, criteria, usage, cards, records, ()))
    proposed = {}
    candidates = [(key, hit, topics) for key, (hit, topics) in hits.items()
                  if "activities" in topics or not evidence.is_catalog(hit)]
    for offset in range(0, len(candidates), GEMINI_BATCH):
        batch = candidates[offset:offset + GEMINI_BATCH]
        urls = {hit.url: key for key, hit, _ in batch}
        try:
            parsed = gemini.structured(*prompts.search_prompt(criteria, [(hit, topics) for _, hit, topics in batch]))
            if not isinstance(parsed, dict) or not isinstance(parsed.get("items"), list):
                raise gemini.GeminiUnavailable("Формат Gemini не соответствует схеме.")
            proposed.update({
                urls[row["url"]]: row for row in parsed["items"][:GEMINI_BATCH]
                if isinstance(row, dict) and isinstance(row.get("url"), str) and row["url"] in urls
            })
        except gemini.GeminiUnavailable as error:
            diagnostics.append(Diagnostic("Gemini", "fallback", f"{error} Применены правила разбора исходного текста."))
            break
    listings, places, deals, cards = _inspect(criteria, hits, proposed, locator, rate)
    plans = _selection(trip, criteria, listings).plans
    diagnostics.append(Diagnostic(
        "Tavily", "ok", f"Ссылок: {len(cards)}. Оценок жилья для расчёта: {len(listings)}. "
        f"Мест: {len(places)}. Акций с подтверждённым сроком: {len(deals)}.",
    ))
    return Discoveries(SearchResult(records=tuple(listings), diagnostics=tuple(diagnostics)),
                       tuple(places), tuple(deals), tuple(cards), _report(trip, criteria, usage, cards, listings, plans))


def describe(user, description, form):
    if not settings.TRIPFORGE_INTELLIGENCE_ENABLED or not settings.GEMINI_API_KEY:
        raise gemini.GeminiUnavailable("Разбор описания появится после настройки Gemini.")
    if not cache.add(f"trip-description:{user.pk}", True, 8):
        raise gemini.GeminiUnavailable("Подождите несколько секунд перед повторным разбором.")
    parsed = gemini.structured(*prompts.description_prompt(description))
    if not isinstance(parsed, dict):
        raise gemini.GeminiUnavailable("Формат Gemini не соответствует схеме.")
    result = {}
    text = description.casefold().replace("ё", "е")
    for field in prompts.TRIP_FIELDS:
        value = parsed.get(field)
        if not isinstance(value, str) or not value:
            continue
        if field in {"start_date", "end_date"}:
            if not evidence.evidenced_date(value, description):
                # Only a complete date with a year is eligible for automatic prefill.
                continue
        elif field in {"planned_guests", "budget", "housing_budget", "max_distance_m"}:
            tokens = [
                token.replace(",", ".") for pattern in NUMERIC_HINTS[field]
                for token in re.findall(pattern, text)
            ]
            value = value.replace(",", ".")
            try:
                if Decimal(value) not in map(Decimal, tokens):
                    continue
            except ArithmeticError:
                continue
        elif field == "housing_types":
            value = [name.strip() for name in value.split(",") if name.strip()]
            if not all(name in evidence.HOUSING_WORDS and re.search(evidence.HOUSING_WORDS[name], text, re.I)
                       for name in value):
                continue
        elif field in {"origin", "destination", "title", "interests"}:
            if value.casefold().replace("ё", "е") not in text and (
                field not in {"origin", "destination"} or not evidence.location_matches(value, text)
            ):
                continue
        elif field == "transport":
            patterns = {"car": "автомобил|машин", "train": "поезд|электричк",
                        "bus": "автобус", "bicycle": "велосипед"}
            if value not in patterns or not re.search(patterns[value], text):
                continue
        elif field == "budget_mode":
            modes = {"total": "на всю|на всех|общий бюджет|бюджет группы|всего", "per_person": "на человек|с человек"}
            if value not in modes or not re.search(modes[value], text):
                continue
        try:
            result[field] = form.fields[field].clean(value)
        except ValidationError:
            continue
    return result
