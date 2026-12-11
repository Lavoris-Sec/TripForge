"""Public links the visitor can open when automatic housing search falls short."""

import re
from datetime import date
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from providers.imports import public_url

HOUSING_DOMAINS = {
    "kufar.by": "Kufar", "travel.kufar.by": "Kufar", "re.kufar.by": "Kufar",
    "realt.by": "Realt", "sutochno.ru": "Суточно.ру", "nochy.by": "Nochy",
    "posutki.by": "Посутки", "dayrent.by": "DayRent", "rentatut.by": "Рентатут",
    "kvartirka.com": "Квартирка", "booking.com": "Booking.com", "ostrovok.ru": "Островок",
    "zamok-kossovo.by": "Отель Пусловских",
}

# Identifiers come from the public search forms and catalog links.
CITY_CATALOGS = {"гродно": ("grodno", "399397"), "лида": ("lida", "407115")}
EPOCH = date(1970, 1, 1)


def source_link(value, *, trip=None):
    """Allow known accommodation sites and remove tracking or redirect parameters."""
    try:
        parts = urlsplit(public_url(value))
    except ValueError:
        return None
    host = parts.hostname.removeprefix("www.")
    if host.endswith(".sutochno.ru"):
        label = HOUSING_DOMAINS["sutochno.ru"]
    else:
        label = HOUSING_DOMAINS.get(host)
    if not label or parts.scheme != "https" or parts.path == "/" or re.search(
        r"(?:^|/)(?:redirect|out|go|login|account|auth)(?:/|$)", parts.path, re.I,
    ):
        return None
    if host == "zamok-kossovo.by" and not re.fullmatch(
        r"/(?:(?:en|ru|by)/)?posetitelyam/pitanie-i-prozhivanie/otel-puslovskikh/?", parts.path,
    ):
        return None
    match = re.search(r"/(?:object/|listing/|vi/[^/]+/|front/searchapp/detail/)?(\d+)/?$", parts.path)
    title = f"{label} · объявление №{match[1]}" if match else f"{label} · посмотреть предложения"
    accepted = set()
    if host == "sutochno.ru" and parts.path.rstrip("/") == "/front/searchapp/search":
        accepted = {"type", "id", "is_apartment", "guests_adults", "occupied", "term"}
    query = {key: value for key, value in parse_qsl(parts.query) if key in accepted}
    if trip and host == "travel.kufar.by" and parts.path.startswith("/l/"):
        query = _kufar_dates(trip)
    if trip and query.get("type") == "city" and query.get("id", "").isdigit():
        query.update(guests_adults=trip.planned_guests, occupied=f"{trip.start_date};{trip.end_date}")
        if catalog := CITY_CATALOGS.get(trip.search_city.casefold()):
            query.update(id=catalog[1], term=trip.search_city)
    return {"url": urlunsplit(("https", host, parts.path, urlencode(query), "")), "domain": host, "title": title}


def _kufar_dates(trip):
    checkin = (trip.start_date - EPOCH).days
    checkout = (trip.end_date - EPOCH).days
    return {"bkcl": f"rn:{checkin},{checkout},1,0"}


def housing_search_links(trip):
    city = trip.search_city
    slug, city_id = CITY_CATALOGS.get(city.casefold(), ("", ""))
    apartments_only = trip.housing_types == ["apartment"]
    lodging = "Квартира посуточно" if apartments_only else "Жильё посуточно"
    query_text = (
        f"{lodging}, {city}, {trip.planned_guests} чел., "
        f"{trip.start_date:%d.%m.%Y} — {trip.end_date:%d.%m.%Y}"
    )
    kufar = "https://travel.kufar.by/"
    if slug:
        kufar += f"l/{slug}/arendovat/kvartiru-na-sutki?" + urlencode(_kufar_dates(trip))
    realt = "https://realt.by/grodno-region/rent/flat-for-day/" if slug == "grodno" else "https://realt.by/booking/"
    sutochno = "https://sutochno.ru/"
    if city_id:
        filters = {
            "type": "city", "id": city_id, "guests_adults": trip.planned_guests,
            "occupied": f"{trip.start_date};{trip.end_date}", "term": city,
        }
        if apartments_only:
            filters["is_apartment"] = 1
        sutochno += "front/searchapp/search?" + urlencode(filters)
    return {
        "query": query_text,
        "sites": [
            {"title": "Kufar", "url": kufar, "hint": "Проверьте даты и укажите число гостей."},
            {"title": "Realt", "url": realt, "hint": "Проверьте город, даты и число гостей в фильтрах."},
            {"title": "Суточно.ру", "url": sutochno,
             "hint": "Город, даты и число гостей переданы." if city_id else "Введите параметры поездки на сайте."},
        ],
    }
