from django.db import models
from django.db.models import Q

from trips.models import Trip, TripMember


class Category(models.TextChoices):
    HOUSING = "housing", "Жильё"
    TRANSPORT = "transport", "Транспорт"
    FOOD = "food", "Питание"
    ACTIVITIES = "activities", "Развлечения"
    OTHER = "other", "Другое"


class BudgetLine(models.Model):
    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name="budget_lines")
    category = models.CharField(max_length=12, choices=Category)
    amount = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["trip", "category"], name="budget_unique_category"),
            models.CheckConstraint(condition=Q(amount__gte=0), name="budget_line_nonnegative"),
        ]


class Expense(models.Model):
    payer = models.ForeignKey(TripMember, on_delete=models.CASCADE, related_name="paid_expenses")
    amount = models.DecimalField("Сумма, BYN", max_digits=10, decimal_places=2)
    category = models.CharField("Категория", max_length=12, choices=Category)
    occurred_on = models.DateField("Дата расхода")
    description = models.CharField("Описание", max_length=160, blank=True)

    class Meta:
        ordering = ["-occurred_on", "-pk"]
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="expense_positive_amount")]


class ExpenseShare(models.Model):
    expense = models.ForeignKey(Expense, on_delete=models.CASCADE, related_name="shares")
    member = models.ForeignKey(TripMember, on_delete=models.CASCADE, related_name="expense_shares")
    amount = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["expense", "member"], name="expense_unique_share"),
            models.CheckConstraint(condition=Q(amount__gte=0), name="expense_share_nonnegative"),
        ]


class Poll(models.Model):
    trip = models.ForeignKey(Trip, on_delete=models.CASCADE, related_name="polls")
    question = models.CharField("Вопрос", max_length=160)
    ends_at = models.DateTimeField("Срок голосования")
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-pk"]


class PollOption(models.Model):
    poll = models.ForeignKey(Poll, on_delete=models.CASCADE, related_name="options")
    label = models.CharField(max_length=120)

    class Meta:
        ordering = ["pk"]
        constraints = [models.UniqueConstraint(fields=["poll", "label"], name="poll_unique_label")]


class Vote(models.Model):
    poll = models.ForeignKey(Poll, on_delete=models.CASCADE, related_name="votes")
    option = models.ForeignKey(PollOption, on_delete=models.CASCADE, related_name="votes")
    member = models.ForeignKey(TripMember, on_delete=models.CASCADE, related_name="votes")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["poll", "member"], name="poll_one_vote")]


class Notification(models.Model):
    member = models.ForeignKey(TripMember, on_delete=models.CASCADE, related_name="notifications")
    text = models.CharField(max_length=160)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)
    telegram_sent_at = models.DateTimeField(null=True, blank=True)
    telegram_attempted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-pk"]
