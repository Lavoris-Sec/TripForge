from django.conf import settings
from django.db import models


class TelegramLink(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="telegram_link")
    telegram_id = models.PositiveBigIntegerField(unique=True)
    linked_at = models.DateTimeField(auto_now_add=True)


class TelegramCode(models.Model):
    """A short code sent to the linked chat. The code itself is derived from the id and the server secret."""

    class Purpose(models.TextChoices):
        RESET = "reset", "Сброс пароля"
        UNLINK = "unlink", "Отвязка Telegram"

    id = models.UUIDField(primary_key=True, editable=False)
    link = models.ForeignKey(TelegramLink, on_delete=models.CASCADE, related_name="codes")
    purpose = models.CharField(max_length=16, choices=Purpose.choices)
    created_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    send_attempted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["link", "purpose", "created_at"])]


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
