from django.db import models

class ProviderGate(models.Model):
    """Share a short provider lease across web workers."""

    key = models.CharField(max_length=45, primary_key=True)
    next_allowed_at = models.DateTimeField()
