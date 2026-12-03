"""Use search and extraction to supplement the existing trip pipeline."""

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError

from providers import evidence, gemini, prompts, tavily
from providers.contracts import Diagnostic, SearchResult

HOUSING_DOMAINS = ("kufar.by", "realt.by", "nochy.by", "posutki.by", "domovita.by")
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


def _queries(trip):
    destination = " ".join(re.findall(r"[^\W\d]+(?:-[^\W\d]+)*", trip.destination))[:100]
    interests = " ".join(word for word in re.findall(r"[\w-]+", trip.interests)
                         if not any(character.isdigit() for character in word))[:110]
    dates = f"{trip.start_date:%d.%m.%Y} — {trip.end_date:%d.%m.%Y}"
    housing = f"{destination} Беларусь квартира дом посуточно отдельное объявление цена BYN за сутки вместимость гостей"
    focused = f'{destination} снять квартиру на сутки "BYN" "гостей" объявление адрес цена {trip.planned_guests} гостей'
    leisure = f"{destination} Беларусь {interests} музеи парки кафе часы работы цены и акции {dates}"
    return (
        ("housing", housing, (), False),
        ("activities", leisure, ("slivki.by", "museum.by", "relax.by"), True),
        ("housing", focused, HOUSING_DOMAINS, False),
    )


def discover(trip, criteria):
    if not settings.TRIPFORGE_INTELLIGENCE_ENABLED:
        return Discoveries(SearchResult())
    if not settings.TAVILY_API_KEY:
        return Discoveries(SearchResult(diagnostics=(Diagnostic("Tavily", "disabled", "Ключ Tavily не настроен."),)))
    hits, diagnostics = {}, []
    for topic, query, domains, prefer in _queries(trip):
        try:
            found = tavily.search(trip.pk, query, domains=domains, prefer_domains=prefer)
        except tavily.SearchUnavailable as error:
            diagnostics.append(Diagnostic("Tavily", "unavailable", str(error)))
            break
        for hit in found:
            if hit.url not in hits:
                hits[hit.url] = (hit, set())
            hits[hit.url][1].add(topic)
    if not hits:
        return Discoveries(SearchResult(diagnostics=tuple(diagnostics) or (
            Diagnostic("Tavily", "empty", "Поиск не вернул ссылок."),)))
    try:
        parsed = gemini.structured(*prompts.search_prompt(criteria, hits.values()))
        if not isinstance(parsed, dict) or not isinstance(parsed.get("items"), list):
            raise gemini.GeminiUnavailable("Формат Gemini не соответствует схеме.")
        proposed = {
            row["url"]: row for row in parsed["items"][:24]
            if isinstance(row, dict) and isinstance(row.get("url"), str) and row["url"] in hits
        }
    except gemini.GeminiUnavailable as error:
        diagnostics.append(Diagnostic("Gemini", "fallback", f"{error} Применены правила разбора исходного текста."))
        proposed = {}
    listings, places, deals, cards = [], [], [], []
    for url, (hit, topics) in hits.items():
        card, listing, place, deal = evidence.verify_hit(criteria, hit, topics, proposed.get(url, {}))
        cards.append(card)
        if listing:
            listings.append(listing)
        if place:
            place["external_id"] = hashlib.sha256(url.encode()).hexdigest()
            places.append(place)
        if deal:
            deals.append(deal)
    diagnostics.append(Diagnostic(
        "Tavily", "ok", f"Ссылок: {len(cards)}. Оценок жилья для расчёта: {len(listings)}. "
        f"Мест: {len(places)}. Акций с подтверждённым сроком: {len(deals)}.",
    ))
    return Discoveries(SearchResult(records=tuple(listings), diagnostics=tuple(diagnostics)),
                       tuple(places), tuple(deals), tuple(cards))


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
