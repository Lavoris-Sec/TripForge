"""Reusable, rights-scoped housing facts and fresh offers for a private trip."""

import hashlib
import json
import re
import unicodedata
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from urllib.parse import urlsplit

from django.conf import settings
from django.utils import timezone

from providers.address import _address_parts
from providers.cities import city_point
from providers.contracts import WEB_SOURCES, Availability, Provenance
from providers.tavily import listing_identity

from .models import HousingIndexEntry, SourceListing

OFFER_AGE = timedelta(minutes=30)
FEES_AGE = timedelta(minutes=15)
AVAILABILITY_AGE = timedelta(minutes=10)
FACT_AGES = {"address": 90, "coordinates": 30, "max_guests": 30, "sleeping_places": 30}
UNIT = re.compile(r"\bкв(?:артира)?\.?\s*(\d+[а-яa-z]?)\s*$", re.I)


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def quote_scope(trip):
    return _digest([trip.search_city.casefold(), str(trip.start_date),
                    str(trip.end_date), trip.planned_guests])


def property_identity(record):
    address = unicodedata.normalize("NFKC", record.address or "").casefold().replace("ё", "е")
    apartment = UNIT.search(address)
    if apartment:
        house, street = _address_parts(address, record.city)
        if house and street:
            return _digest(["unit", city_point(record.city) or record.city.casefold().strip(),
                            sorted(street), house, apartment[1]])
    return _digest(["source", listing_identity(record.source_url)])


def _retention_allowed(record):
    return record.provenance == Provenance.LIVE and _allowed_origin(record.source, record.source_url)


def _allowed_origin(source, url):
    host = (urlsplit(url).hostname or "").lower()
    return ((source == "osm" and host in {"openstreetmap.org", "www.openstreetmap.org"})
            or host in settings.TRIPFORGE_HOUSING_INDEX_DOMAINS)


def reuse_facts(owner, records):
    allowed = {property_identity(record) for record in records if _retention_allowed(record)}
    stored = HousingIndexEntry.objects.filter(owner=owner, identity__in=allowed)
    by_identity = {entry.identity: entry.facts for entry in stored}
    now = timezone.now()
    for record in records:
        facts = by_identity.get(property_identity(record)) if _retention_allowed(record) else None
        if not facts:
            yield record
            continue
        changes = {}
        for field, age in FACT_AGES.items():
            saved = facts.get(field)
            if (not saved or not _allowed_origin(saved["source"], saved["source_url"])
                    or datetime.fromisoformat(saved["observed_at"]) < now - timedelta(days=age)):
                continue
            if field == "coordinates":
                if record.latitude is None and (not record.address or record.address == saved.get("address")):
                    lat, lon = saved["value"]
                    changes.update(latitude=Decimal(lat), longitude=Decimal(lon),
                                   coordinate_source=saved.get("coordinate_source", ""),
                                   coordinate_precision=saved.get("coordinate_precision", ""))
            elif getattr(record, field) is None:
                changes[field] = saved["value"]
        yield replace(record, **changes) if changes else record


def observe(owner, records):
    """Keep factual values with their original observation times, never raw page content."""
    for record in records:
        if not _retention_allowed(record):
            continue
        entry, _ = HousingIndexEntry.objects.select_for_update().get_or_create(
            owner=owner, identity=property_identity(record),
        )
        stamp = record.fetched_at.isoformat()
        observed = {field: getattr(record, field) for field in FACT_AGES if field != "coordinates"}
        if record.address and record.latitude is not None and record.longitude is not None:
            observed["coordinates"] = [str(record.latitude), str(record.longitude)]
        for field, value in observed.items():
            old = entry.facts.get(field)
            if value is not None and (not old or record.fetched_at >= datetime.fromisoformat(old["observed_at"])):
                entry.facts[field] = {"value": value, "observed_at": stamp,
                                     "source_url": record.source_url, "source": record.source}
                if field == "coordinates":
                    entry.facts[field]["address"] = record.address
                    entry.facts[field]["coordinate_source"] = record.coordinate_source
                    entry.facts[field]["coordinate_precision"] = record.coordinate_precision
        entry.save(update_fields=["facts", "updated_at"])


def refresh_offer(record, now):
    if record.source not in WEB_SOURCES:
        return record
    if record.fetched_at < now - OFFER_AGE:
        return None
    changes = {}
    if record.fetched_at < now - FEES_AGE:
        changes.update(fees=None, price_from=True)
    checked = record.availability_checked_at
    if checked is None or checked < now - AVAILABILITY_AGE:
        changes.update(availability=Availability.UNKNOWN, availability_from=None,
                       availability_to=None, availability_checked_at=None)
    return replace(record, **changes) if changes else record


def reusable_offers(trip):
    now = timezone.now()
    rows = SourceListing.objects.filter(trip=trip, source__in=WEB_SOURCES, quote_scope=quote_scope(trip),
                                        fetched_at__gte=now - OFFER_AGE).order_by("-fetched_at")[:40]
    return tuple(filter(None, (refresh_offer(row.as_record(), now) for row in rows)))


def merge_offers(*collections):
    """Use one offer per proven unit and give newer dated evidence precedence."""
    unique = {}
    for record in (item for collection in collections for item in collection):
        key = property_identity(record)
        old = unique.get(key)
        if old is None or (record.fetched_at, record.availability_checked_at is not None) >= (
            old.fetched_at, old.availability_checked_at is not None
        ):
            unique[key] = record
    return tuple(unique.values())
