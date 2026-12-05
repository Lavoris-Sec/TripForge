from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings

from providers.names import short_name
from providers.photos import allowed_photo


def listing_photos(trip):
    return dict(trip.source_listings.exclude(photo_url="").values_list("source_url", "photo_url"))


def plan_cards(items, trip, *, photos=None, criteria=None):
    if photos is None:
        photos = listing_photos(trip)
    nights = (trip.end_date - trip.start_date).days
    if criteria and "check_in" in criteria and "check_out" in criteria:
        nights = (date.fromisoformat(criteria["check_out"]) - date.fromisoformat(criteria["check_in"])).days
    result = []
    for snapshot in items:
        item = snapshot.copy()
        item["display_title"] = short_name(item["title"])
        item["photo_url"] = allowed_photo(photos.get(item["source_url"]), settings.TRIPFORGE_HOUSING_IMAGE_DOMAINS)
        item["base_nightly"] = Decimal(item["price"]) if item.get("price_unit") == "night" and item.get("price") else None
        item["average_nightly"] = ((Decimal(item["cost"]) / nights).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                                   if nights > 0 else None)
        result.append(item)
    return result
