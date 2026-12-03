"""Use the published NBRB rate for a preliminary RUB-to-BYN budget."""

from datetime import date
from decimal import Decimal

from django.core.cache import cache
from django.utils import timezone

from .http import ProviderResponseError, fetch_json

RATE_URL = "https://api.nbrb.by/exrates/rates/RUB"


def rub_rate():
    today = timezone.localdate()
    key = f"nbrb:rub:{today.isoformat()}"
    stored = cache.get(key)
    if stored is not None:
        return stored or None
    try:
        data = fetch_json("GET", RATE_URL, timeout=4, retries=0, params={"parammode": 2})
        day = date.fromisoformat(data["Date"][:10])
        scale = Decimal(str(data["Cur_Scale"]))
        value = Decimal(str(data["Cur_OfficialRate"]))
        if data["Cur_Abbreviation"] != "RUB" or day != today or not 0 < scale <= 10000 or not 0 < value <= 10000:
            raise ValueError
        rate = value / scale
    except (ArithmeticError, KeyError, TypeError, ValueError, ProviderResponseError):
        cache.set(key, False, 120)
        return None
    cache.set(key, rate, 3600)
    return rate
