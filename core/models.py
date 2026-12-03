from django.db import models

class ProviderGate(models.Model):
    """Share a short provider lease across web workers."""

    key = models.CharField(max_length=45, primary_key=True)
    next_allowed_at = models.DateTimeField()


class ProviderState(models.Model):
    """Operational counters without request bodies, results, or credentials."""

    name = models.CharField(max_length=30, primary_key=True)
    requests = models.PositiveIntegerField(default=0)
    errors = models.PositiveIntegerField(default=0)
    checked_at = models.DateTimeField(null=True)
    outcome = models.CharField(max_length=40, blank=True)
    disabled_until = models.DateTimeField(null=True)
    disabled_reason = models.CharField(max_length=40, blank=True)
    remaining = models.PositiveIntegerField(null=True)
    balance_checked_at = models.DateTimeField(null=True)

    class Meta:
        verbose_name = "состояние интеграции"
        verbose_name_plural = "состояние интеграций"
