"""Conservative local budgets for the free provider plans."""

from datetime import timedelta
from time import monotonic

from django.conf import settings
from django.db import OperationalError, transaction
from django.db.models import F
from django.utils import timezone

from core.models import ProviderGate, ProviderState
from trips.models import SearchCounter

from .http import ProviderResponseError, fetch_json, provider_deadline

# Exa is measured in thousandths of a US dollar. Other providers use their
# documented per-call credits. Lifetime counters have no periodic reset.
LIMITS = {
    "exa": {"day": 140, "month": 1400},
    "serper": {"day": 15, "lifetime": 2000},
    "firecrawl": {"day": 8, "month": 80},
    "geoapify": {"day": 180, "month": 1800},
    "locationiq": {"day": 100, "month": 1000},
}
KEY_SETTINGS = {name: f"{name.upper()}_API_KEY" for name in LIMITS}
MIN_INTERVAL = {"geoapify": 0.25, "locationiq": 1.05}


def enabled(name):
    return bool(getattr(settings, KEY_SETTINGS[name]))


def _reserve(name, cost, now):
    if not enabled(name):
        raise ProviderResponseError(reason="disabled")
    state, _ = ProviderState.objects.get_or_create(name=name)
    if state.disabled_until and state.disabled_until > now:
        raise ProviderResponseError(reason=state.disabled_reason)
    date = timezone.localtime(now)
    keys = {"day": date.strftime("%Y-%m-%d"), "month": date.strftime("%Y-%m"), "lifetime": "all"}
    # A rejected request must release all period reservations together.
    with transaction.atomic():
        if interval := MIN_INTERVAL.get(name):
            gate = f"api:{name}"
            ProviderGate.objects.get_or_create(key=gate, defaults={"next_allowed_at": now})
            if not ProviderGate.objects.filter(key=gate, next_allowed_at__lte=now).update(
                next_allowed_at=now + timedelta(seconds=interval),
            ):
                raise ProviderResponseError(reason="local_rate_limit")
        for period, limit in LIMITS[name].items():
            key = f"provider:{name}:{keys[period]}"
            SearchCounter.objects.get_or_create(pk=key)
            if not SearchCounter.objects.filter(pk=key, used__lte=limit - cost).update(used=F("used") + cost):
                raise ProviderResponseError(reason=f"local_{period}_limit")
        ProviderState.objects.filter(pk=name).update(requests=F("requests") + 1)


def request(name, cost, method, url, **kwargs):
    deadline = provider_deadline.get()
    if deadline is not None and monotonic() >= deadline:
        raise ProviderResponseError(reason="timeout")
    try:
        _reserve(name, cost, timezone.now())
    except OperationalError:
        raise ProviderResponseError(reason="quota_store") from None
    fields = {"outcome": "ok"}
    try:
        return fetch_json(method, url, retries=0, **kwargs)
    except ProviderResponseError as error:
        reason = f"http_{error.status}" if error.status is not None else error.reason
        fields.update(errors=F("errors") + 1, outcome=reason)
        if error.status in (401, 402, 403, 429, 503):
            seconds = {401: 3600, 402: 86400, 403: 3600, 429: 120, 503: 45}
            cooldown = max(seconds[error.status], error.retry_after or 0)
            fields.update(disabled_until=timezone.now() + timedelta(seconds=cooldown), disabled_reason=reason)
        raise
    finally:
        try:
            ProviderState.objects.filter(pk=name).update(checked_at=timezone.now(), **fields)
        except OperationalError:
            # The request was already conservatively charged before transmission.
            pass
