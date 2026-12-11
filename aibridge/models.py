import uuid

from django.conf import settings
from django.db import models


class AIRequest(models.Model):
    """One prompt waiting for an answer from any AI chat, carried by the bridge console."""

    class Kind(models.TextChoices):
        EXTRACT = "extract", "Разбор найденных страниц"
        DESCRIBE = "describe", "Разбор описания поездки"
        HOUSING = "housing", "Поиск жилья по первоисточникам"
        REFINE = "refine", "Уточнение черновика"

    class Status(models.TextChoices):
        PENDING = "pending", "Ждёт ответа"
        CLAIMED = "claimed", "Взят в работу"
        ANSWERED = "answered", "Ответ получен"
        DONE = "done", "Ответ применён"
        FAILED = "failed", "Не удалось применить"
        EXPIRED = "expired", "Время вышло"
        CANCELLED = "cancelled", "Отменён"

    OPEN = (Status.PENDING, Status.CLAIMED)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING, db_index=True)
    title = models.CharField(max_length=200)
    prompt = models.TextField()
    schema = models.JSONField(default=dict, blank=True)
    context = models.JSONField(default=dict, blank=True)
    needs_web = models.BooleanField(default=False)
    needs_check = models.BooleanField(default=False)
    answer = models.JSONField(null=True, blank=True)
    error = models.TextField(blank=True)
    rejected_answers = models.PositiveSmallIntegerField(default=0)
    trip = models.ForeignKey("trips.Trip", null=True, blank=True, on_delete=models.CASCADE, related_name="ai_requests")
    run = models.ForeignKey("trips.PipelineRun", null=True, blank=True, on_delete=models.CASCADE,
                            related_name="ai_requests")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="ai_requests")
    created_at = models.DateTimeField(auto_now_add=True)
    deadline_at = models.DateTimeField()
    claimed_at = models.DateTimeField(null=True, blank=True)
    claimed_by = models.CharField(max_length=60, blank=True)
    claim_key = models.CharField(max_length=64, blank=True, editable=False)
    lease_until = models.DateTimeField(null=True, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("created_at",)
        verbose_name = "запрос к ИИ"
        verbose_name_plural = "запросы к ИИ"

    def __str__(self):
        return f"{self.get_kind_display()}: {self.title}"


class ConsoleHeartbeat(models.Model):
    """The last time a bridge console asked for work. The site waits for answers only while one is online."""

    name = models.CharField(max_length=60, unique=True)
    seen_at = models.DateTimeField()
    autopilot = models.BooleanField(default=False)
    version = models.CharField(max_length=20, blank=True)

    class Meta:
        verbose_name = "консоль моста"
        verbose_name_plural = "консоли моста"

    def __str__(self):
        return self.name
