"""Response policies for private trip pages and their static dependencies."""

import re

from django.conf import settings
from django.utils.cache import add_never_cache_headers

DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*", re.ASCII)


class PrivateResponsePolicy:
    def __init__(self, get_response):
        self.get_response = get_response
        image_domains = sorted(domain for domain in settings.TRIPFORGE_HOUSING_IMAGE_DOMAINS if DOMAIN.fullmatch(domain))
        images = " ".join(("'self'", "data:", "https://tile.openstreetmap.org", "https://unpkg.com",
                           *(f"https://{domain}" for domain in image_domains)))
        self.policy = ("default-src 'self'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'; "
                       "object-src 'none'; script-src 'self' https://unpkg.com; "
                       "style-src 'self' 'unsafe-inline' https://unpkg.com; "
                       f"img-src {images}")

    def __call__(self, request):
        response = self.get_response(request)
        if response.get("Content-Type", "").startswith("text/html"):
            response.setdefault("Content-Security-Policy", self.policy)
        if getattr(request, "user", None) and request.user.is_authenticated:
            add_never_cache_headers(response)
        return response
