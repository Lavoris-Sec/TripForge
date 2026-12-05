from decimal import Decimal, InvalidOperation

from django import template
from django.utils.formats import number_format

register = template.Library()


@register.filter
def distance_km(meters):
    try:
        km = Decimal(meters) / 1000
        return f"{number_format(km, decimal_pos=3).rstrip('0').rstrip(',.')} км"
    except (InvalidOperation, TypeError, ValueError):
        return ""


@register.filter
def travel_duration(seconds):
    try:
        minutes = (int(seconds) + 59) // 60
    except (TypeError, ValueError, OverflowError):
        return ""
    hours, remainder = divmod(minutes, 60)
    return f"{hours} ч {remainder} мин" if hours else f"{remainder} мин"
