"""Read project settings from one local file without shell expansion."""

import os

from dotenv import dotenv_values


def load_local_settings(path):
    try:
        with path.open(encoding="utf-8-sig") as file:
            values = dotenv_values(stream=file, interpolate=False)
    except FileNotFoundError:
        return
    for key, value in values.items():
        if value is not None and (
            key.startswith(("TRIPFORGE_", "DJANGO_", "POSTGRES_"))
            or key in {"HEIGIT_API_KEY", "TELEGRAM_BOT_TOKEN", "BRAVE_SEARCH_API_KEY"}
        ):
            os.environ.setdefault(key, value)
