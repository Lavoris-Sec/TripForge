"""Structured text generation on the Gemini Developer API."""

import json

from django.conf import settings
from django.core.cache import cache

from .http import ProviderResponseError, fetch_json

MODELS = {"gemini-3.1-flash-lite"}


class GeminiUnavailable(Exception):
    pass


def structured(system, data, schema):
    if not settings.GEMINI_API_KEY:
        raise GeminiUnavailable("Ключ Gemini не настроен.")
    model = settings.GEMINI_MODEL
    if model not in MODELS:
        raise GeminiUnavailable("Для выбранной модели не подтверждён бесплатный режим TripForge.")
    if cache.get("gemini:cooldown"):
        raise GeminiUnavailable("Gemini временно ограничил запросы.")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": json.dumps(data, ensure_ascii=False)}]}],
        "generationConfig": {
            "responseMimeType": "application/json", "responseJsonSchema": schema, "maxOutputTokens": 6500,
            "thinkingConfig": {"thinkingLevel": "MINIMAL"},
        },
    }
    try:
        result = fetch_json("POST", url, timeout=12, retries=0, payload=payload,
                            headers={"x-goog-api-key": settings.GEMINI_API_KEY})
        candidate = result["candidates"][0]
        if candidate.get("finishReason") != "STOP":
            raise ValueError
        return json.loads("".join(part["text"] for part in candidate["content"]["parts"]
                                  if not part.get("thought")))
    except ProviderResponseError as error:
        if error.status == 429:
            cache.set("gemini:cooldown", True, 60)
        raise GeminiUnavailable("Gemini временно недоступен." if error.status is None
                                else f"Gemini вернул HTTP {error.status}.") from None
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError):
        raise GeminiUnavailable("Gemini не вернул полный структурированный ответ.") from None
