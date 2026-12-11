from datetime import time

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from providers.cities import split_endpoint


class BudgetMode(models.TextChoices):
    TOTAL = "total", "На всю группу"
    PER_PERSON = "per_person", "На человека"


class Transport(models.TextChoices):
    CAR = "car", "Автомобиль"
    TRAIN = "train", "Поезд"
    BUS = "bus", "Автобус"
    BICYCLE = "bicycle", "Велосипед"
    OTHER = "other", "Другой"


HOUSING_CHOICES = (
    ("apartment", "Квартира"), ("house", "Дом"), ("room", "Комната"),
    ("hotel", "Гостиница"), ("hostel", "Хостел"),
)


class Trip(models.Model):
    title = models.CharField("Название", max_length=120)
    origin = models.CharField("Город отправления", max_length=100)
    destination = models.CharField("Город назначения", max_length=100)
    origin_point = models.CharField("Точка отправления", max_length=200, blank=True)
    destination_point = models.CharField("Конечная точка", max_length=200, blank=True)
    start_date = models.DateField("Дата заезда")
    end_date = models.DateField("Дата выезда")
    planned_guests = models.PositiveSmallIntegerField("Плановое число гостей")
    budget_mode = models.CharField("Тип общего бюджета", max_length=12, choices=BudgetMode)
    budget = models.DecimalField("Бюджет, BYN", max_digits=10, decimal_places=2)
    housing_budget = models.DecimalField("Бюджет жилья, BYN", max_digits=10, decimal_places=2)
    transport = models.CharField("Транспорт", max_length=12, choices=Transport)
    housing_types = models.JSONField("Виды жилья", default=list, blank=True)
    max_distance_m = models.PositiveIntegerField("Максимум между объектами, м", default=1500)
    interests = models.CharField("Интересы группы", max_length=500, blank=True)
    planned_departure = models.TimeField("Отправление в день заезда", default=time(9), blank=True, null=True)
    check_in_time = models.TimeField("Время заселения", default=time(14), blank=True, null=True)
    check_out_time = models.TimeField("Время выселения", default=time(11), blank=True, null=True)
    return_time = models.TimeField("Выезд обратно в последний день", blank=True, null=True)
    fuel_distance_km = models.DecimalField("Общий пробег вручную, км", max_digits=7, decimal_places=1,
                                           blank=True, null=True, validators=[MinValueValidator(0)])
    fuel_consumption = models.DecimalField("Расход автомобиля, л/100 км", max_digits=5, decimal_places=2,
                                           blank=True, null=True, validators=[MinValueValidator(0)])
    fuel_price = models.DecimalField("Цена топлива, BYN/л", max_digits=5, decimal_places=2,
                                     blank=True, null=True, validators=[MinValueValidator(0)])
    car_count = models.PositiveSmallIntegerField("Количество автомобилей", default=1, validators=[
        MinValueValidator(1), MaxValueValidator(1000),
    ])
    fuel_round_trip = models.BooleanField("Учесть обратную дорогу по той же дистанции", default=False)
    food_daily_rate = models.DecimalField("Питание на человека в день, BYN", max_digits=7, decimal_places=2,
                                          blank=True, null=True, validators=[MinValueValidator(0)])
    food_days = models.PositiveSmallIntegerField("Дней питания вручную", blank=True, null=True,
                                                 validators=[MinValueValidator(1)])
    is_demo = models.BooleanField(default=False, editable=False)
    members = models.ManyToManyField(settings.AUTH_USER_MODEL, through="TripMember", related_name="trips")

    class Meta:
        ordering = ["-start_date", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(end_date__gt=F("start_date")), name="trip_end_after_start",
            ),
            models.CheckConstraint(
                condition=Q(planned_guests__gte=1, budget__gte=0, housing_budget__gte=0),
                name="trip_valid_group_and_budgets",
            ),
        ]

    @property
    def total_budget(self):
        return self.budget * self.planned_guests if self.budget_mode == BudgetMode.PER_PERSON else self.budget

    def endpoint(self, role):
        city, old_point = split_endpoint(getattr(self, role))
        return city, getattr(self, f"{role}_point") or old_point

    @property
    def search_city(self):
        return self.endpoint("destination")[0]

    def __str__(self):
        return self.title


class TripRole(models.TextChoices):
    ORGANIZER = "organizer", "Организатор"
    MEMBER = "member", "Участник"


class MemberStatus(models.TextChoices):
    ACTIVE = "active", "Активен"
    REVOKED = "revoked", "Доступ отозван"


class TripMember(models.Model):
    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="trip_memberships")
    role = models.CharField(max_length=12, choices=TripRole, default=TripRole.MEMBER)
    status = models.CharField(max_length=12, choices=MemberStatus, default=MemberStatus.ACTIVE)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["trip", "user"], name="trip_unique_user"),
            models.UniqueConstraint(
                fields=["trip"], condition=Q(role=TripRole.ORGANIZER), name="trip_one_organizer",
            ),
        ]


class Invitation(models.Model):
    id = models.UUIDField(primary_key=True, editable=False)
    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name="invitations")
    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)


class Preference(models.Model):
    membership = models.OneToOneField(TripMember, on_delete=models.CASCADE, related_name="preference")
    housing_types = models.JSONField("Предпочтительные виды жилья", default=list, blank=True)
    interests = models.CharField("Что хотелось бы посетить", max_length=500, blank=True)
    personal_budget = models.DecimalField(
        "Личный бюджет, BYN", max_digits=10, decimal_places=2, null=True, blank=True,
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(personal_budget__isnull=True) | Q(personal_budget__gte=0),
                name="preference_valid_budget",
            ),
        ]


class PipelineRun(models.Model):
    class Mode(models.TextChoices):
        FAST = "fast", "Быстрый"
        BALANCED = "balanced", "Сбалансированный"
        EXTENDED = "extended", "Расширенный"

    class Status(models.TextChoices):
        QUEUED = "queued", "В очереди"
        RUNNING = "running", "Выполняется"
        COMPLETE = "complete", "Готово"
        PARTIAL = "partial", "Частично готово"
        FAILED = "failed", "Прервано"

    class RefinementStatus(models.TextChoices):
        QUEUED = "queued", "Ожидает уточнения"
        RUNNING = "running", "Уточняется"
        COMPLETE = "complete", "Уточнение готово"
        FAILED = "failed", "Уточнение недоступно"

    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name="pipeline_runs")
    status = models.CharField(max_length=8, choices=Status, default=Status.RUNNING)
    search_mode = models.CharField(max_length=8, choices=Mode, default=Mode.BALANCED)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    stages = models.JSONField(default=list, blank=True)
    budget = models.JSONField(default=dict, blank=True)
    intelligence = models.JSONField(default=list, blank=True)
    search_stats = models.JSONField(default=dict, blank=True)
    refinement_status = models.CharField(max_length=8, choices=RefinementStatus, blank=True, default="")
    refinement_started_at = models.DateTimeField(null=True, blank=True)
    refinement = models.JSONField(default=dict, blank=True)
    operator_pending = models.BooleanField(default=False)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
    )
    continuation_requested = models.BooleanField(default=False)
    housing_search = models.ForeignKey(
        "accommodations.SearchRun", on_delete=models.SET_NULL, null=True, blank=True,
    )

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(fields=["trip"], condition=Q(status__in=("queued", "running")),
                                    name="pipeline_one_active"),
        ]


class OperatorHeartbeat(models.Model):
    seen_at = models.DateTimeField()


class SearchCounter(models.Model):
    """Reserve provider quota across workers before issuing a network request."""

    key = models.CharField(max_length=64, primary_key=True)
    used = models.PositiveIntegerField(default=0)


class SearchResponse(models.Model):
    """A short-lived Tavily response or a lease for an identical in-flight request."""

    key = models.CharField(max_length=64, primary_key=True)
    trip = models.ForeignKey(Trip, on_delete=models.CASCADE)
    expires_at = models.DateTimeField(db_index=True)
    hits = models.JSONField(null=True)
