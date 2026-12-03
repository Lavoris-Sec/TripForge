"""Read bounded CSV/JSON input without fetching links or executing HTML."""

import csv
import io
import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .contracts import Diagnostic, HousingType, Listing, PriceUnit, Provenance, SearchResult
from .search import mark_duplicates

MAX_BYTES = 1024 * 1024
MAX_RECORDS = 1000
REQUIRED_FIELDS = {"source", "source_url", "title", "type", "city", "price", "currency", "price_unit"}
DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
NUMBER = re.compile(r"[+-]?[0-9]{1,9}(?:[.,][0-9]{1,6})?")


def public_url(value: str) -> str:
    """Validate a displayed HTTP(S) link. Future network adapters need DNS checks too."""
    try:
        if len(value) > 2048 or any(c.isspace() or ord(c) < 32 or c == "\\" for c in value):
            raise ValueError
        url = urlsplit(value)
        host = (url.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        if (
            url.scheme not in {"http", "https"} or url.username is not None
            or url.port is not None or not DOMAIN.fullmatch(host) or len(host) > 253
            or host.endswith((".localhost", ".local", ".internal", ".invalid", ".test", ".onion"))
        ):
            raise ValueError
        return urlunsplit((url.scheme, host, url.path or "/", url.query, ""))
    except (UnicodeError, ValueError):
        raise ValueError("source_url: ожидается HTTP(S)-ссылка с доменным именем без учётных данных.") from None


def _text(row: dict, field: str, *, required: bool = True, max_length: int = 200) -> str | None:
    value = row.get(field)
    if value is None or value == "":
        if required:
            raise ValueError(f"{field}: обязательное поле.")
        return None
    if not isinstance(value, str) or any(c in value for c in "<>") or any(ord(c) < 32 for c in value):
        raise ValueError(f"{field}: ожидается обычный текст.")
    value = " ".join(value.split())
    if not value or len(value) > max_length:
        raise ValueError(f"{field}: ожидается непустой текст длиной до {max_length} символов.")
    return value


def _number(
    row: dict, field: str, minimum: int, maximum: int, *, places: int = 0, required: bool = False,
) -> Decimal | None:
    value = row.get(field)
    if value is None or value == "":
        if required:
            raise ValueError(f"{field}: обязательное поле.")
        return None
    raw = str(value).strip()
    if not NUMBER.fullmatch(raw):
        raise ValueError(f"{field}: ожидается число.")
    value = Decimal(raw.replace(",", "."))
    if not minimum <= value <= maximum or value != round(value, places):
        raise ValueError(f"{field}: диапазон {minimum}–{maximum}, до {places} знаков после запятой.")
    return value


def normalize_listing(row: dict, provenance: Provenance, imported_at: datetime) -> Listing:
    latitude = _number(row, "latitude", -90, 90, places=6)
    longitude = _number(row, "longitude", -180, 180, places=6)
    if (latitude is None) != (longitude is None):
        raise ValueError("Укажите обе координаты или оставьте обе пустыми.")
    currency = _text(row, "currency", max_length=3).upper()
    if currency != "BYN":
        raise ValueError("currency: поддерживается BYN.")
    source = _text(row, "source", max_length=40).casefold()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", source):
        raise ValueError("source: используйте латинские буквы, цифры, дефис или подчёркивание.")
    try:
        housing_type = HousingType(_text(row, "type"))
        price_unit = PriceUnit(_text(row, "price_unit"))
    except ValueError:
        raise ValueError("Укажите допустимые значения type и price_unit.") from None
    price_from = str(row.get("price_from") or "false").strip().casefold()
    if price_from not in {"true", "false", "0", "1"}:
        raise ValueError("price_from: ожидается true или false.")
    capacity = _number(row, "capacity", 1, 1000)
    room_count = _number(row, "room_count", 1, 1000)
    return Listing(
        source=source,
        external_id=_text(row, "external_id", required=False),
        source_url=public_url(_text(row, "source_url", max_length=2048)),
        title=_text(row, "title"),
        type=housing_type,
        city=_text(row, "city", max_length=100),
        address=_text(row, "address", required=False),
        latitude=latitude,
        longitude=longitude,
        capacity=int(capacity) if capacity is not None else None,
        room_count=int(room_count) if room_count is not None else None,
        price=_number(row, "price", 0, 9999999, places=2, required=True),
        currency=currency,
        price_unit=price_unit,
        fees=_number(row, "fees", 0, 9999999, places=2),
        price_from=price_from in {"true", "1"},
        fetched_at=imported_at,
        provenance=Provenance.DEMO if source == "demo" else provenance,
    )


def import_listings(path: Path, *, demo: bool = False) -> SearchResult:
    """Return valid records alongside diagnostics without including raw input in errors."""
    with path.open("rb") as file:
        data = file.read(MAX_BYTES + 1)
    return parse_listings(data, path.suffix, demo=demo)


def parse_listings(data: bytes, suffix: str, *, demo: bool = False) -> SearchResult:
    suffix = suffix.casefold()
    if suffix not in {".csv", ".json"}:
        raise ValueError("Поддерживаются только файлы CSV и JSON.")
    if len(data) > MAX_BYTES:
        raise ValueError("Размер файла превышает 1 МиБ.")
    try:
        content = data.decode("utf-8-sig")
        if suffix == ".json":
            rows = json.loads(content, parse_float=Decimal)
            if not isinstance(rows, list):
                raise ValueError("В JSON ожидается массив записей.")
            start = 1
        else:
            reader = csv.DictReader(io.StringIO(content, newline=""), strict=True)
            fields = reader.fieldnames or []
            if not REQUIRED_FIELDS.issubset(fields) or len(set(fields)) != len(fields):
                raise ValueError("В CSV нужны уникальные заголовки всех обязательных полей.")
            rows = list(reader)
            start = 2
    except (UnicodeDecodeError, csv.Error, json.JSONDecodeError, RecursionError):
        raise ValueError("Файл должен содержать корректный CSV или JSON в UTF-8.") from None
    if len(rows) > MAX_RECORDS:
        raise ValueError("Разрешено не больше 1000 записей за один импорт.")

    provenance = Provenance.DEMO if demo else Provenance.IMPORT
    imported_at = datetime.now(timezone.utc)
    numbered_records, diagnostics = [], []
    for row_number, row in enumerate(rows, start):
        try:
            if not isinstance(row, dict) or None in row:
                raise ValueError("Ожидается запись с именованными полями.")
            numbered_records.append((row_number, normalize_listing(row, provenance, imported_at)))
        except ValueError as error:
            diagnostics.append(Diagnostic(provenance, "invalid", str(error), row_number))

    records = []
    marked = mark_duplicates([record for _, record in numbered_records])
    for (row_number, _), (record, duplicate) in zip(numbered_records, marked, strict=True):
        if duplicate:
            diagnostics.append(Diagnostic(provenance, "duplicate", "Повтор предложения.", row_number))
        else:
            records.append(record)
    return SearchResult(
        tuple(records), tuple(sorted(diagnostics, key=lambda diagnostic: diagnostic.row)),
        complete=not any(diagnostic.code == "invalid" for diagnostic in diagnostics),
    )
