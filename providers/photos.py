"""Use only explicit photo URLs from domains approved for embedding."""

import re
from urllib.parse import urlsplit

from .imports import public_url


def allowed_photo(value, domains):
    if not isinstance(value, str) or not value:
        return ""
    try:
        url = urlsplit(public_url(value))
    except ValueError:
        return ""
    if (url.scheme == "https" and url.hostname in domains and not url.query
            and re.search(r"\.(?:png|jpe?g|webp|avif)$", url.path, re.I)):
        return url.geturl()
    return ""
