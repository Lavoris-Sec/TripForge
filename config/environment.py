"""Read project settings from one local file without shell expansion."""

import os

from dotenv import dotenv_values
from django.core.exceptions import ImproperlyConfigured


def load_local_settings(path):
    try:
        with path.open(encoding="utf-8-sig") as file:
            values = dotenv_values(stream=file, interpolate=False)
    except FileNotFoundError:
        return
    except UnicodeError:
        raise ImproperlyConfigured("The local .env must be UTF-8.") from None
    for key, value in values.items():
        if value is not None and (
            key.startswith(("TRIPFORGE_", "DJANGO_", "POSTGRES_"))
            or key in {"HEIGIT_API_KEY", "TELEGRAM_BOT_TOKEN", "BRAVE_SEARCH_API_KEY",
                       "TAVILY_API_KEY", "GEMINI_API_KEY", "GEMINI_MODEL", "DADATA_API_KEY",
                       "NOMINATIM_ENABLED", "NOMINATIM_BASE_URL", "NOMINATIM_USER_AGENT",
                       "EXA_API_KEY", "SERPER_API_KEY", "FIRECRAWL_API_KEY", "GEOAPIFY_API_KEY",
                       "LOCATIONIQ_API_KEY"}
        ):
            os.environ.setdefault(key, value)
