"""Use bounded, structured requests to Gemini Developer API Free Tier models."""

import json
from dataclasses import dataclass, field
from time import sleep

from django.conf import settings
from django.core.cache import cache
from django.db import OperationalError
from django.db.models import F
from django.utils import timezone

from trips.models import SearchCounter

from .http import ProviderResponseError, fetch_json

MODELS = ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite")
ERRORS = {
    "rate_limit": "Gemini вернул HTTP 429: исчерпан лимит запросов модели.",
    "unavailable": "Gemini вернул HTTP 503: модель временно недоступна.",
    "network": "Не удалось установить соединение с Gemini.",
    "timeout": "Gemini не ответил за отведённое время.",
    "schema": "Gemini не вернул JSON требуемой структуры.",
}


class GeminiUnavailable(Exception):
    def __init__(self, message, *, kind="configuration", attempts=()):
        super().__init__(message)
        self.kind = kind
        self.attempts = tuple(attempts)


@dataclass
class RequestBudget:
    limit: int = 6
    used: int = 0
    failures: list = field(default_factory=list)
    successful_models: set = field(default_factory=set)

    def reserve(self):
        if self.used >= self.limit:
            raise GeminiUnavailable("Исчерпан локальный лимит обращений к Gemini для этого запуска.", kind="limit")
        now = timezone.now()
        key = f"gemini:minute:{now:%Y%m%d%H%M}"
        if not cache.add(key, 1, 120) and cache.incr(key) > 6:
            raise GeminiUnavailable("Достигнут локальный минутный предел запросов Gemini.", kind="limit")
        day = f"gemini:day:{now:%Y%m%d}"
        try:
            SearchCounter.objects.get_or_create(key=day)
            updated = SearchCounter.objects.filter(key=day, used__lt=60).update(used=F("used") + 1)
        except OperationalError:
            raise GeminiUnavailable("Суточный счётчик Gemini временно недоступен.", kind="limit") from None
        if not updated:
            raise GeminiUnavailable("Достигнут локальный суточный предел запросов Gemini.", kind="limit")
        self.used += 1


def _failure(error):
    if error.status in (429, 503):
        return "rate_limit" if error.status == 429 else "unavailable"
    if error.status is not None:
        return "http"
    return "schema" if error.reason == "invalid_response" else error.reason


def _parse(result, schema):
    candidate = result["candidates"][0]
    if candidate.get("finishReason") != "STOP":
        raise ValueError
    parsed = json.loads("".join(part["text"] for part in candidate["content"]["parts"] if not part.get("thought")))
    if not isinstance(parsed, dict) or ("items" in schema.get("required", ()) and not isinstance(parsed.get("items"), list)):
        raise ValueError
    return parsed


def structured(system, data, schema, *, budget=None):
    if not settings.GEMINI_API_KEY:
        raise GeminiUnavailable("Ключ Gemini не настроен.")
    preferred = settings.GEMINI_MODEL
    if preferred not in MODELS:
        raise GeminiUnavailable("Для выбранной модели не подтверждён бесплатный режим TripForge.")
    alternative = next(model for model in MODELS if model != preferred)
    if cache.get(f"gemini:pause:{preferred}"):
        preferred, alternative = alternative, preferred
    budget = budget or RequestBudget(2)
    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": json.dumps(data, ensure_ascii=False)}]}],
        "generationConfig": {
            "responseMimeType": "application/json", "responseJsonSchema": schema, "maxOutputTokens": 6500,
            "thinkingConfig": {"thinkingLevel": "MINIMAL"},
        },
    }
    attempts = []
    model = preferred
    for attempt in range(2):
        if cache.get(f"gemini:pause:{model}"):
            break
        try:
            budget.reserve()
        except GeminiUnavailable as error:
            if attempts:
                break
            raise error
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            result = fetch_json("POST", url, timeout=9, retries=0, payload=payload,
                                headers={"x-goog-api-key": settings.GEMINI_API_KEY})
            answer = _parse(result, schema)
            budget.successful_models.add(model)
            return answer
        except ProviderResponseError as error:
            kind = _failure(error)
            message = ERRORS.get(kind) or f"Gemini вернул HTTP {error.status}."
            attempts.append((model, kind, message))
            budget.failures.append({"model": model, "kind": kind, "message": message})
            if kind in {"rate_limit", "unavailable"}:
                cache.set(f"gemini:pause:{model}", True, max(error.retry_after or 0, 60 if kind == "rate_limit" else 20))
                model = alternative
            elif kind not in {"network", "timeout"}:
                break
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError):
            attempts.append((model, "schema", ERRORS["schema"]))
            budget.failures.append({"model": model, "kind": "schema", "message": ERRORS["schema"]})
            break
        if attempt == 0 and not cache.get(f"gemini:pause:{model}") and budget.used < budget.limit:
            sleep(1)
    if not attempts:
        raise GeminiUnavailable("Gemini временно ограничил запросы обеих моделей.", kind="rate_limit")
    _, kind, message = attempts[-1]
    details = " ".join(f"{name} · {detail}" for name, _, detail in attempts)
    raise GeminiUnavailable(details or message, kind=kind, attempts=attempts)
