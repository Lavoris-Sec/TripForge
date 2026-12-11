from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.db.models import Q
from django.utils import timezone

from .models import TelegramLink

REQUEST_INTERVAL = timedelta(minutes=2)


class TelegramResetToken(PasswordResetTokenGenerator):
    key_salt = "tripforge.telegram.password-reset"

    def _now(self):
        # The web server and the bot can run in different time zones.
        return datetime.now(UTC).replace(tzinfo=None)

    def _make_hash_value(self, link, timestamp):
        # Replacing the Telegram binding invalidates codes from the old chat.
        return f"{super()._make_hash_value(link.user, timestamp)}:{link.pk}:{link.linked_at.isoformat()}"


reset_token = TelegramResetToken()


def request_reset(username):
    now = timezone.now()
    TelegramLink.objects.filter(
        user__username=username, user__is_active=True,
    ).exclude(user__password__startswith="!").filter(
        Q(password_reset_requested_at__isnull=True)
        | Q(password_reset_requested_at__lte=now - REQUEST_INTERVAL),
    ).update(password_reset_requested_at=now, password_reset_pending=True)


def pending_ids():
    return list(TelegramLink.objects.filter(
        password_reset_pending=True, user__is_active=True,
        password_reset_requested_at__gte=timezone.now() - timedelta(seconds=settings.PASSWORD_RESET_TIMEOUT),
    ).order_by("password_reset_requested_at").values_list("pk", flat=True)[:20])


def claim_reset(link_id):
    link = TelegramLink.objects.select_related("user").filter(
        pk=link_id, user__is_active=True, password_reset_pending=True,
        password_reset_requested_at__gte=timezone.now() - timedelta(seconds=settings.PASSWORD_RESET_TIMEOUT),
    ).first()
    if link is None or not link.user.has_usable_password():
        return None
    claimed = TelegramLink.objects.filter(
        pk=link.pk, user__is_active=True, password_reset_pending=True,
        password_reset_requested_at=link.password_reset_requested_at,
    ).update(password_reset_pending=False)
    if claimed:
        return link.telegram_id, reset_token.make_token(link)
