from django.conf import settings
from django.db import models


class TelegramLink(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="telegram_link")
    telegram_id = models.PositiveBigIntegerField(unique=True)
    linked_at = models.DateTimeField(auto_now_add=True)
    password_reset_requested_at = models.DateTimeField(null=True, blank=True)
    password_reset_pending = models.BooleanField(default=False)


class TelegramLinkCode(models.Model):
    id = models.UUIDField(primary_key=True, editable=False)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    digest = models.CharField(max_length=64, unique=True, editable=False)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)


class TelegramExpenseReceipt(models.Model):
    """Prevent replays of the same delivered Telegram message."""

    link = models.ForeignKey(TelegramLink, on_delete=models.CASCADE)
    message_id = models.PositiveBigIntegerField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["link", "message_id"], name="telegram_expense_message_once")]
