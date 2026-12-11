from django.contrib.auth import get_user_model

from . import codes, sender
from .models import TelegramCode, TelegramLink


def link_for(username):
    """The linked chat of an active account that has a password, or None. Never tells the caller why."""
    user = get_user_model().objects.filter(username=username, is_active=True).first()
    if user is None or not user.has_usable_password():
        return None
    return TelegramLink.objects.filter(user=user).first()


def request_reset(username):
    link = link_for(username)
    if link is None:
        return
    record = codes.issue(link, TelegramCode.Purpose.RESET)
    if record is not None:
        sender.deliver_code_soon(record)
