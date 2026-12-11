"""Use search and extraction to supplement the existing trip pipeline."""

import hashlib
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from itertools import combinations
from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.utils import timezone

from accommodations.engine import allocate, distinct_web_units, haversine_m, select_plans, stay_cost
from accommodations.housing_index import merge_offers, property_identity
from providers import ai, billing, brave, evidence, exa, firecrawl, gemini, prompts, serper, tavily
from providers.address import AddressResolver, _address_parts
from providers.contracts import Availability, Diagnostic, SearchResult
from providers.exchange import rub_rate
from providers.fallback import FallbackManager
from providers.search import ProviderUnavailable

from .models import PipelineRun

HOUSING_DOMAINS = (
    "travel.kufar.by", "realt.by", "nochy.by", "posutki.by", "sutochno.ru", "kvartirka.com",
    "kvartiranasutki.by", "check-in.by", "staybook.by",
)
GEMINI_BATCH = 4
BRIDGE_BATCH = 10
MODE_TARGETS = {PipelineRun.Mode.FAST: 1, PipelineRun.Mode.BALANCED: 3, PipelineRun.Mode.EXTENDED: 5}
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
    destination = " ".join(re.findall(r"[^\W\d]+(?:-[^\W\d]+)*", trip.search_city))[:100]
    interest_terms = {"музеи", "парки", "кафе", "выставки", "театр", "архитектура", "природа",
                      "рестораны", "спорт", "история", "концерты", "зоопарк"}
    interests = " ".join(word for word in re.findall(r"[\w-]+", trip.interests.casefold()) if word in interest_terms)[:110]
    dates = f"{trip.start_date:%d.%m.%Y} — {trip.end_date:%d.%m.%Y}"
    sizes = range(2, 6) if 5 <= trip.planned_guests <= 10 else range(max(1, trip.planned_guests - 3), trip.planned_guests + 1)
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


def _inspect(trip, criteria, hits, proposed, locator, rate, *, final=False):
    eligible, places, deals, cards = [], [], [], []
    for key, (hit, topics) in hits.items():
        card, listing, place, deal = evidence.verify_hit(criteria, hit, topics, proposed.get(key, {}), rub_rate=rate)
        if listing:
            eligible.append((listing, card))
        cards.append(card)
        if place:
            place["external_id"] = hashlib.sha256(key.encode()).hexdigest()
            places.append(place)
        if deal:
            deals.append(deal)
    group = 5 <= criteria.guests <= 10
    streets = {item.source_url: frozenset(_address_parts(item.address or "", item.city)[1]) for item, _ in eligible}
    counts = Counter(streets.values())
    pair_priority = Counter()
    if group:
        priced = [item for item, _ in eligible if (item.address or item.latitude is not None)
                  and item.availability != Availability.UNAVAILABLE
                  and (not trip.housing_types or item.type in trip.housing_types)]
        for first, second in combinations(priced, 2):
            if first.capacity + second.capacity < criteria.guests:
                continue
            _, costs = allocate((first, second), criteria.guests, (criteria.check_out - criteria.check_in).days)
            if sum(costs) <= trip.housing_budget:
                for item, neighbor in ((first, second), (second, first)):
                    pair_priority[item.source_url] += 2 if neighbor.latitude is not None else 1
    eligible.sort(key=lambda pair: (-pair_priority[pair[0].source_url],
                                    -counts[streets[pair[0].source_url]] if streets[pair[0].source_url] else 0,
                                    _stay_cost(pair[0], criteria)))
    if group:
        locator.prepare([item for item, _ in eligible if item.availability != Availability.UNAVAILABLE
                         and _stay_cost(item, criteria) <= trip.housing_budget
                         and streets[item.source_url]
                         and (final or counts[streets[item.source_url]] > 1)])
    listings = []
    for listing, card in eligible:
        street = streets[listing.source_url]
        promising = not group or final or pair_priority[listing.source_url] or street and counts[street] > 1
        if (promising and listing.availability != Availability.UNAVAILABLE
                and _stay_cost(listing, criteria) <= trip.housing_budget):
            listing, source = locator.resolve(listing, reserve=2 if group and not final else 0)
            if source:
                card.update(latitude=float(listing.latitude), longitude=float(listing.longitude), coordinate_source=source)
                card["missing"] = [field for field in card["missing"] if field != "точные координаты для расчёта расстояния"]
        listings.append(listing)
    return listings, places, deals, cards


def _neighborhood(cards, city, searched):
    """Use a verified address as a search hint. Only the engine checks the actual distance."""
    ready = [card for card in cards if card.get("classification") in {"confirmed", "preliminary"} and card.get("address")]
    ready.sort(key=lambda card: (card["latitude"] is None, Decimal(card.get("price_byn") or card["price"]), -card["capacity"]))
    for card in ready:
        parts = card["address"].split(",")
        street_part = parts[0]
        if len(parts) > 1 and evidence.location_matches(city, street_part):
            street_part = parts[1]
        street = " ".join(re.findall(r"[^\W\d]+", street_part))[:75]
        if not street or street.casefold() in searched:
            continue
        searched.add(street.casefold())
        district = card.get("district") or ""
        phrase = f'{city} "{street}" {district} квартиры рядом посуточно 2 гостя 3 гостя 4 гостя 5 гостей адрес цена за ночь'
        return "housing", phrase, HOUSING_DOMAINS, True
    return None


def _stay_cost(listing, criteria):
    return stay_cost(listing, (criteria.check_out - criteria.check_in).days)


def _pair_statistics(trip, criteria, listings):
    candidates = [
        item for item in listings if item.availability != Availability.UNAVAILABLE
        and (not trip.housing_types or item.type in trip.housing_types)
        and _stay_cost(item, criteria) <= trip.housing_budget
    ]
    checks = {"pairs_with_seats": 0, "pairs_within_budget": 0, "pairs_with_coordinates": 0,
              "ambiguous_pairs": 0, "pairs_within_distance": 0}
    for first, second in combinations(candidates, 2):
        if first.capacity + second.capacity < criteria.guests:
            continue
        checks["pairs_with_seats"] += 1
        _, costs = allocate((first, second), criteria.guests, (criteria.check_out - criteria.check_in).days)
        if sum(costs) > trip.housing_budget:
            continue
        checks["pairs_within_budget"] += 1
        if None in (first.latitude, first.longitude, second.latitude, second.longitude):
            continue
        checks["pairs_with_coordinates"] += 1
        if not distinct_web_units(first, second):
            checks["ambiguous_pairs"] += 1
            continue
        distance = haversine_m((float(first.latitude), float(first.longitude)),
                               (float(second.latitude), float(second.longitude)))
        if distance <= trip.max_distance_m:
            checks["pairs_within_distance"] += 1
    return checks


def _refinement(cards, city):
    candidate = next((card for card in cards if card["kind"] == "housing" and card.get("missing")
                      and (card.get("address") or card.get("price") or card.get("capacity"))), None)
    if candidate is not None:
        # Keep names and addresses as plain keywords and use the exact publisher as a preference.
        subject = " ".join(re.findall(r"[\w-]+", candidate["address"] or candidate["title"]))[:110]
        terms = {"цена": "цена BYN", "период оплаты": "за сутки", "вместимость": "максимум гостей",
                 "адрес": "улица номер дома", "сборы": "доплата сбор", "доступность на даты": "наличие на даты"}
        missing = " ".join(terms[field] for field in candidate["missing"] if field in terms)
        if missing:
            return "housing", f"{city} {subject} {missing}", (candidate["source"],), True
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
        elif _stay_cost(listing, criteria) > trip.housing_budget:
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
        "combinations": len(plans), "multi_object_combinations": sum(len(plan.listings) > 1 for plan in plans),
        **_pair_statistics(trip, criteria, listings),
    }


def _enough(plans, mode, guests):
    return len(plans) >= MODE_TARGETS[mode] and (
        mode == PipelineRun.Mode.FAST or not 5 <= guests <= 10 or any(len(plan.listings) > 1 for plan in plans)
    )


def _restored_cards(seed, fresh):
    observed = {property_identity(item): item.fetched_at for item in fresh}
    for item in seed:
        latest = observed.get(property_identity(item))
        if latest is not None and latest >= item.fetched_at:
            continue
        missing = []
        if item.fees is None:
            missing.append("сборы")
        if item.latitude is None:
            missing.append("точные координаты для расчёта расстояния")
        if item.availability == Availability.UNKNOWN:
            missing.append("доступность на даты")
        yield {
            "url": item.source_url, "source": urlsplit(item.source_url).hostname, "kind": "housing", "title": item.title,
            "address": item.address, "price": str(item.price), "currency": item.currency, "unit": item.price_unit,
            "capacity": item.capacity, "max_guests": item.max_guests, "sleeping_places": item.sleeping_places,
            "retrieval": item.source, "coordinate_source": item.coordinate_source,
            "included_guests": item.included_guests,
            "extra_guest_price": str(item.extra_guest_price) if item.extra_guest_price is not None else None,
            "fetched_at": item.fetched_at.isoformat(), "availability": item.availability, "missing": missing,
            "classification": "confirmed" if item.availability == Availability.AVAILABLE and not item.price_from
            else "reference" if item.availability == Availability.UNAVAILABLE else "preliminary", "reused": True,
        }


def discover(trip, criteria, *, locator=None, mode=PipelineRun.Mode.BALANCED, continuation=False, seed=(),
             seek_activities=True, seek_housing=True):
    if not settings.TRIPFORGE_INTELLIGENCE_ENABLED:
        return Discoveries(SearchResult(), cards=tuple(_restored_cards(seed, ())))
    locator = locator or AddressResolver()
    hits, proposed, diagnostics = {}, {}, []
    credit_limit = 10 if mode == PipelineRun.Mode.EXTENDED or continuation else 8
    group = 5 <= criteria.guests <= 10
    usage = tavily.Usage(max_credits=credit_limit - (1 if group and mode != PipelineRun.Mode.FAST else 0),
                         continuation=continuation)
    extracted_ids = set()
    searched_streets = set()
    discovered_links = {}
    extracted_catalogs = set()
    rate = None
    rate_checked = False
    blocked = not settings.TAVILY_API_KEY
    if blocked:
        diagnostics.append(Diagnostic("Tavily", "disabled", "Ключ Tavily не настроен."))

    def selection(fresh):
        return _selection(trip, criteria, merge_offers(seed, fresh)).plans

    def neighborhood(cards):
        previous = [
            {"address": item.address, "price": str(item.price), "capacity": item.capacity,
             "latitude": item.latitude, "classification": "preliminary"}
            for item in seed if item.availability != Availability.UNAVAILABLE
        ]
        return _neighborhood([*cards, *previous], criteria.city, searched_streets)

    def unpack():
        nonlocal rate, rate_checked
        if not rate_checked and any(
            "housing" in topics and re.search(r"₽|\bRUB\b", hit.text) for hit, topics in hits.values()
        ):
            rate, rate_checked = rub_rate(), True
        return _inspect(trip, criteria, hits, {}, locator, rate)

    def remember(found, topic):
        for hit in found:
            key = tavily.listing_identity(hit.url)
            previous, topics = hits.get(key, (hit, set()))
            if previous.provider == hit.provider:
                if len(hit.text) > len(previous.text):
                    previous = hit
            else:
                def quality(candidate):
                    card, listing, place, deal = evidence.verify_hit(criteria, candidate, topics | {topic}, {}, rub_rate=rate)
                    return bool(listing or place or deal), len(card["facts"]), len(candidate.text)
                # Check both cards as separate observations. Mixing fragments can
                # associate a different tariff or date with an otherwise valid offer.
                if quality(hit) > quality(previous):
                    previous = hit
            if previous is hit:
                proposed.pop(key, None)
            hits[key] = (previous, topics | {topic})
        return bool(found)

    def query(step, depth="basic", *, country=None):
        nonlocal blocked
        if blocked:
            return
        topic, request, domains, prefer = step
        if topic == "housing" and not seek_housing:
            return
        try:
            found = tavily.search(trip.pk, request, domains=domains, prefer_domains=prefer,
                                  depth=depth, country=country, usage=usage,
                                  max_results=6 if topic == "activities" else 10)
        except tavily.SearchUnavailable as error:
            diagnostics.append(Diagnostic("Tavily", error.code, str(error)))
            blocked = error.stop
            return
        return remember(found, topic)

    def enrich(cards, *, include_catalog=False):
        nonlocal blocked
        if blocked:
            return
        addresses = {card["url"]: card for card in cards}
        missing_facts = {"цена", "тариф в BYN", "период оплаты", "тариф для выбранных дат", "вместимость",
                         "адрес", "сборы", "точные координаты для расчёта расстояния", "доступность на даты"}
        candidates = [
            (key, hit) for key, (hit, topics) in hits.items()
            if "housing" in topics and key not in extracted_ids and not evidence.is_catalog(hit)
            and (not hit.text or missing_facts.intersection(addresses[hit.url].get("missing", ())))
        ]
        candidates.sort(key=lambda pair: (
            pair[0] not in discovered_links,
            not any(street in (pair[1].title + " " + discovered_links.get(pair[0], "")).casefold()
                    for street in searched_streets),
            not bool(re.search(r"/\d{4,}/?$", pair[1].url.split("?")[0])),
            addresses[pair[1].url]["price"] is None, addresses[pair[1].url]["capacity"] is None,
        ))
        targets = candidates[:5]
        if include_catalog and not extracted_catalogs:
            catalog = next((
                (key, hit) for key, (hit, topics) in hits.items() if "housing" in topics and evidence.is_catalog(hit)
                and re.search(r"https?://(?:[a-z-]+\.sutochno\.ru|travel\.kufar\.by)/", hit.url)
            ), None)
            if catalog:
                targets = [catalog, *targets[:4]]
        if not targets:
            return
        try:
            found = tavily.extract(trip.pk, tuple(hit for _, hit in targets), usage=usage)
        except tavily.SearchUnavailable as error:
            diagnostics.append(Diagnostic("Tavily", error.code, str(error)))
            blocked = error.stop
            return
        extracted_ids.update(key for key, _ in targets)
        for hit in found:
            key = tavily.listing_identity(hit.url)
            hits[key] = (hit, hits[key][1])
            if evidence.is_catalog(hit):
                extracted_catalogs.add(key)
            for url, label, hint in hit.linked_listings:
                identity = tavily.listing_identity(url)
                if identity not in hits and len(discovered_links) < 16:
                    hits[identity] = (tavily.SearchHit(url, label, "", hit.fetched_at), {"housing"})
                    discovered_links[identity] = hint

    primary, leisure, focused, dated, capacity = _queries(trip)
    query(primary)
    if seek_activities:
        query(leisure)
    records, _, _, cards = unpack()
    plans = selection(records)
    for step in (focused, capacity, dated):
        if blocked or (_enough(plans, mode, criteria.guests) and not continuation):
            break
        if group and len(searched_streets) < (2 if continuation else 1):
            adjacent = neighborhood(cards)
            if adjacent:
                query(adjacent, country="belarus")
                records, _, _, cards = unpack()
                plans = selection(records)
                if _enough(plans, mode, criteria.guests) and not continuation:
                    break
        query(step)
        records, _, _, cards = unpack()
        plans = selection(records)
    if not blocked and (continuation or not _enough(plans, mode, criteria.guests)):
        enrich(cards, include_catalog=group and (mode == PipelineRun.Mode.EXTENDED or continuation))
        records, _, _, cards = unpack()
        plans = selection(records)
        if discovered_links and not _enough(plans, mode, criteria.guests):
            enrich(cards)
            records, _, _, cards = unpack()
            plans = selection(records)
    if not blocked and (continuation or not _enough(plans, mode, criteria.guests)):
        area = neighborhood(cards) if group else None
        refinement = area or _refinement(cards, criteria.city)
        if refinement:
            query(refinement, country="belarus" if area else None)
        records, _, _, cards = unpack()
        plans = selection(records)
    if not blocked and (continuation or not _enough(plans, mode, criteria.guests)):
        if mode == PipelineRun.Mode.EXTENDED or not plans:
            qualifier = "похожие объявления тот же район" if continuation else "отдельные карточки с адресом"
            query(("housing", f"{capacity[1]} {qualifier}", HOUSING_DOMAINS, True), depth="advanced")
        records, _, _, cards = unpack()
        if mode == PipelineRun.Mode.EXTENDED or continuation:
            enrich(cards)
            records, _, _, cards = unpack()
    gemini_budget = gemini.RequestBudget()
    considered = set()
    gemini_stopped = False

    def structure():
        nonlocal gemini_stopped
        if gemini_stopped:
            return
        candidates = [
            (key, hit, topics) for key, (hit, topics) in hits.items()
            if (key, hit.fetched_at) not in considered and ("activities" in topics or not evidence.is_catalog(hit))
        ]
        size = BRIDGE_BATCH if ai.bridge_ready() and (
            settings.TRIPFORGE_AI_ROUTE != "api_first" or not settings.GEMINI_API_KEY) else GEMINI_BATCH
        for offset in range(0, len(candidates), size):
            batch = candidates[offset:offset + size]
            urls = {hit.url: key for key, hit, _ in batch}
            considered.update((key, hit.fetched_at) for key, hit, _ in batch)
            try:
                parsed = ai.structured(*prompts.search_prompt(criteria, [(hit, topics) for _, hit, topics in batch]),
                                       budget=gemini_budget, kind="extract", trip=trip,
                                       title=f"Разбор найденных страниц: {criteria.city}, {len(batch)} шт.")
                if not isinstance(parsed, dict) or not isinstance(parsed.get("items"), list):
                    raise gemini.GeminiUnavailable("Формат Gemini не соответствует схеме.")
                proposed.update({
                    urls[row["url"]]: row for row in parsed["items"][:size]
                    if isinstance(row, dict) and isinstance(row.get("url"), str) and row["url"] in urls
                })
            except gemini.GeminiUnavailable as error:
                diagnostics.append(Diagnostic("Gemini", "fallback", f"{error} Применены правила разбора исходного текста."))
                gemini_stopped = True
                break

    structure()
    listings, places, deals, cards = _inspect(trip, criteria, hits, proposed, locator, rate, final=True)
    plans = selection(listings)
    usage.max_credits = credit_limit
    if group and not blocked and (continuation or not _enough(plans, mode, criteria.guests)):
        adjacent = neighborhood(cards)
        if adjacent:
            query(adjacent, country="belarus")
            unpack()  # Refresh the exchange rate if the new results introduce RUB.
            structure()
            listings, places, deals, cards = _inspect(trip, criteria, hits, proposed, locator, rate, final=True)
            plans = selection(listings)
        if not _enough(plans, mode, criteria.guests) and mode == PipelineRun.Mode.EXTENDED and usage.reserved < credit_limit:
            enrich(cards, include_catalog=not extracted_catalogs)
            unpack()
            structure()
            listings, places, deals, cards = _inspect(trip, criteria, hits, proposed, locator, rate, final=True)
            plans = selection(listings)
    if seek_activities and mode != PipelineRun.Mode.FAST and not deals and not blocked and usage.reserved < usage.max_credits:
        supplement = FallbackManager(attempts=1, seconds=8)
        offers = ("activities", f"{criteria.city} скидки музеи кафе акции условия срок действия "
                  f"{criteria.check_in:%d.%m.%Y} — {criteria.check_out:%d.%m.%Y}",
                  ("slivki.by", "relax.by"), True)
        if supplement.attempt("deals", "Tavily", lambda: query(offers)):
            structure()
            listings, places, deals, cards = _inspect(trip, criteria, hits, proposed, locator, rate, final=True)
            plans = selection(listings)
    supplemental = FallbackManager(attempts=6, seconds=38)

    def needs_housing():
        return seek_housing and not _enough(plans, mode, criteria.guests)

    def integrate():
        unpack()
        structure()
        records, sights, discounts, cards = _inspect(trip, criteria, hits, proposed, locator, rate, final=True)
        return records, sights, discounts, cards, selection(records)

    for key, search in (("exa", exa.search), ("serper", serper.search)):
        if not billing.enabled(key):
            continue
        if needs_housing():
            adjacent = neighborhood(cards) if group else None
            refinement = _refinement(cards, criteria.city)
            targeted = adjacent or (refinement if key == "serper" else None)
            _, request, domains, _ = targeted or capacity
            request = f"{request} на {criteria.check_in:%d.%m.%Y} — {criteria.check_out:%d.%m.%Y}"
            # A broad search complements the targeted query when a domain has few listings.
            found = supplemental.attempt("housing", key, lambda: search(request, domains=domains if targeted else ()))
            if found:
                remember(found, "housing")
                listings, places, deals, cards, plans = integrate()
        if seek_activities and (not places or not deals and mode != PipelineRun.Mode.FAST):
            if not places:
                request = leisure[1]
                domains = ()
            else:
                request = f"{criteria.city} Беларусь скидка акция действует до {criteria.check_out:%d.%m.%Y}"
                domains = ("slivki.by", "relax.by") if key == "serper" else ()
            found = supplemental.attempt("activities", key, lambda: search(request, domains=domains))
            if found:
                remember(found, "activities")
                listings, places, deals, cards, plans = integrate()
    if billing.enabled("firecrawl") and settings.TRIPFORGE_FIRECRAWL_DOMAINS:
        missing = {"цена", "период оплаты", "вместимость", "адрес", "сборы"}
        targets = {card["url"] for card in cards if missing.intersection(card.get("missing", ()))}
        candidate = next((hit for hit, topics in hits.values() if needs_housing() and "housing" in topics and hit.url in targets
                          and firecrawl.allowed(hit.url) and not evidence.is_catalog(hit)), None)
        category = "housing"
        if candidate is None and needs_housing() and settings.BRAVE_SEARCH_API_KEY:
            links = supplemental.attempt("housing", "brave", lambda: brave.discover_links(criteria),
                                         errors=(ProviderUnavailable,)) or ()
            candidate = next((tavily.SearchHit(url, "", "", timezone.now(), provider="firecrawl")
                              for url, _ in links if firecrawl.allowed(url)
                              and not evidence.is_catalog(tavily.SearchHit(url, "", "", timezone.now()))), None)
        if candidate is None and seek_activities and not deals:
            deal_urls = {card["url"] for card in cards if card["kind"] == "deal"}
            candidate = next((hit for hit, _ in hits.values() if hit.url in deal_urls and firecrawl.allowed(hit.url)), None)
            category = "activities"
        if candidate:
            extended = supplemental.attempt("listing", "firecrawl", lambda: firecrawl.extract(candidate))
            if extended:
                identity = tavily.listing_identity(candidate.url)
                hits[identity] = (extended, hits.get(identity, (None, set()))[1] | {category})
                listings, places, deals, cards, plans = integrate()
    messages = {"ok": "Получены материалы для проверки.", "unavailable": "Провайдер временно недоступен.",
                "insufficient": "Данных в ответе недостаточно."}
    for gap, key, outcome in supplemental.outcomes:
        diagnostics.append(Diagnostic(key, outcome, messages[outcome]))
    diagnostics.append(Diagnostic(
        "Поиск", "ok" if hits else "empty", f"Ссылок: {len(cards)}. Оценок жилья для расчёта: {len(listings)}. "
        f"Мест: {len(places)}. Акций с подтверждённым сроком: {len(deals)}.",
    ))
    restored = list(_restored_cards(seed, listings))
    restored_urls = {entry["url"] for entry in restored}
    return Discoveries(SearchResult(records=tuple(listings), diagnostics=tuple(diagnostics)),
                       tuple(places), tuple(deals), (*restored, *(card for card in cards if card["url"] not in restored_urls)), {
                           **_report(trip, criteria, usage, cards, listings, plans),
                           "neighborhood_queries": len(searched_streets),
                           "reused_offers": len(seed),
                           "address_attempts": len(locator.attempted),
                           "photon_lookups": locator.photon_calls,
                           "catalog_links": len(discovered_links),
                           "gemini_requests": gemini_budget.used,
                           "gemini_failures": gemini_budget.failures,
                           "gemini_models": sorted(gemini_budget.successful_models),
                           "fallback_attempts": supplemental.outcomes,
                       })


class DescriptionDeferred(Exception):
    """The description went to the bridge console; the answer arrives later."""

    def __init__(self, request):
        super().__init__("Описание передано в консоль ИИ.")
        self.request = request


def describe(user, description, form):
    api_ready = ai.api_allowed() and settings.TRIPFORGE_INTELLIGENCE_ENABLED and settings.GEMINI_API_KEY
    bridge_ready = ai.bridge_ready()
    if not api_ready and not bridge_ready:
        raise gemini.GeminiUnavailable("Разбор описания появится после настройки Gemini или консоли ИИ.")
    if not cache.add(f"trip-description:{user.pk}", True, 8):
        raise gemini.GeminiUnavailable("Подождите несколько секунд перед повторным разбором.")
    parsed = None
    if api_ready and not (bridge_ready and settings.TRIPFORGE_AI_ROUTE == "bridge_first"):
        try:
            parsed = gemini.structured(*prompts.description_prompt(description))
        except gemini.GeminiUnavailable:
            if not bridge_ready:
                raise
    if parsed is None:
        from aibridge import gateway, prompting

        system, data, schema = prompts.description_prompt(description)
        raise DescriptionDeferred(gateway.submit(
            gateway.Kind.DESCRIBE, prompting.render(system, data, schema), title="Разбор описания поездки",
            schema=schema, seconds=settings.TRIPFORGE_BRIDGE_DESCRIBE_SECONDS, user=user,
            context={"description": description},
        ))
    return description_fields(parsed, description, form)


def description_fields(parsed, description, form):
    """Keep only the fields the description itself supports, whoever produced the parse."""
    if not isinstance(parsed, dict):
        raise gemini.GeminiUnavailable("Формат ответа не соответствует схеме.")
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
