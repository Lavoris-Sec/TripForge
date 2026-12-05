"""Normalized records shared by importers and provider adapters."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

WEB_SOURCES = frozenset({"tavily", "exa", "serper", "firecrawl"})


class Provenance(StrEnum):
    LIVE = "live"
    IMPORT = "import"
    DEMO = "demo"


class Availability(StrEnum):
    UNKNOWN = "unknown"
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"


class HousingType(StrEnum):
    APARTMENT = "apartment"
    HOUSE = "house"
    ROOM = "room"
    HOTEL = "hotel"
    HOSTEL = "hostel"


class PriceUnit(StrEnum):
    NIGHT = "night"
    STAY = "stay"


@dataclass(frozen=True, slots=True)
class SearchCriteria:
    city: str
    check_in: date
    check_out: date
    guests: int

    def __post_init__(self):
        city = " ".join(self.city.split())
        if not city or len(city) > 100 or any(c in city for c in "<>"):
            raise ValueError("Укажите название города длиной до 100 символов.")
        if self.check_out <= self.check_in:
            raise ValueError("Дата выезда должна быть позже даты заезда.")
        if self.guests < 1:
            raise ValueError("Укажите положительное число гостей.")
        object.__setattr__(self, "city", city)


@dataclass(frozen=True, slots=True)
class Listing:
    source: str
    external_id: str | None
    source_url: str
    title: str
    type: HousingType
    city: str
    address: str | None
    latitude: Decimal | None
    longitude: Decimal | None
    capacity: int | None
    room_count: int | None
    price: Decimal
    currency: str
    price_unit: PriceUnit
    fees: Decimal | None
    price_from: bool
    fetched_at: datetime
    provenance: Provenance
    availability: Availability = Availability.UNKNOWN
    availability_from: date | None = None
    availability_to: date | None = None
    availability_checked_at: datetime | None = None
    max_guests: int | None = None
    sleeping_places: int | None = None
    included_guests: int | None = None
    extra_guest_price: Decimal | None = None
    coordinate_source: str = ""
    coordinate_precision: str = ""
    photo_url: str = ""


@dataclass(frozen=True, slots=True)
class Diagnostic:
    source: str
    code: str
    message: str
    row: int | None = None


@dataclass(frozen=True, slots=True)
class HousingReference:
    title: str
    source_url: str
    type: HousingType
    address: str | None
    latitude: float
    longitude: float
    capacity: int | None
    fetched_at: datetime
    source: str = "osm"


@dataclass(frozen=True, slots=True)
class SearchResult:
    records: tuple[Listing, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()
    complete: bool = True
    references: tuple[HousingReference, ...] = ()


class ListingAdapter(Protocol):
    source: str

    def search(self, criteria: SearchCriteria) -> SearchResult: ...
