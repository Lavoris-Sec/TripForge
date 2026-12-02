import re
from decimal import Decimal

from django import forms
from django.db.models import Q
from django.utils import timezone

from trips.models import MemberStatus, TripMember

from .calculations import equal_shares
from .models import Category, Expense, Poll, PollOption

MONEY = re.compile(r"[0-9]{1,8}(?:[.,][0-9]{1,2})?")


class BudgetForm(forms.Form):
    def __init__(self, *args, trip, **kwargs):
        super().__init__(*args, **kwargs)
        self.trip = trip
        initial = dict(trip.budget_lines.values_list("category", "amount"))
        for value, label in Category.choices:
            self.fields[value] = forms.DecimalField(
                label=f"{label}, BYN", max_digits=10, decimal_places=2, min_value=Decimal(0),
                required=False, initial=initial.get(value),
            )

    def clean(self):
        data = super().clean()
        if sum((value or Decimal(0) for value in data.values()), Decimal(0)) > self.trip.total_budget:
            raise forms.ValidationError("Сумма статей превышает общий бюджет группы.")
        if (data.get(Category.HOUSING) or Decimal(0)) > self.trip.housing_budget:
            self.add_error(Category.HOUSING, "Статья превышает бюджет жилья.")
        return data


class ExpenseForm(forms.ModelForm):
    amount = forms.DecimalField(label="Сумма, BYN", max_digits=10, decimal_places=2, min_value=Decimal("0.01"))
    participants = forms.ModelMultipleChoiceField(label="Кому распределить расход", queryset=TripMember.objects.none())
    split_mode = forms.ChoiceField(label="Распределение", choices=[("equal", "Поровну"), ("manual", "Свои суммы")])
    manual = forms.CharField(
        label="Свои суммы", required=False, max_length=40000,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Для распределения своими суммами введите по строке на выбранного участника. Пример: traveler=10,50.",
    )

    class Meta:
        model = Expense
        fields = ("amount", "category", "occurred_on", "description")
        widgets = {"occurred_on": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})}

    def __init__(self, *args, trip, **kwargs):
        super().__init__(*args, **kwargs)
        expense = self.instance if self.instance.pk else None
        existing = list(expense.shares.select_related("member__user")) if expense else []
        self.fields["participants"].queryset = trip.memberships.filter(
            Q(status=MemberStatus.ACTIVE) | Q(pk__in=[share.member_id for share in existing]),
        ).select_related("user").order_by("user__username", "pk")
        self.fields["participants"].label_from_instance = lambda member: member.user.get_username()
        if expense:
            self.initial.update(
                participants=[share.member_id for share in existing], split_mode="manual",
                manual="\n".join(f"{share.member.user.get_username()}={share.amount}" for share in existing),
            )
        else:
            self.initial["occurred_on"] = timezone.localdate()

    def clean(self):
        data = super().clean()
        participants, amount, mode = data.get("participants"), data.get("amount"), data.get("split_mode")
        if not participants or amount is None or not mode:
            return data
        if mode == "equal":
            data["shares"] = equal_shares(amount, (member.pk for member in participants))
            return data
        names = {member.user.get_username(): member.pk for member in participants}
        shares = {}
        for row in data.get("manual", "").splitlines():
            if not row.strip():
                continue
            name, _, raw = row.partition("=")
            identifier = names.get(name.strip())
            if identifier is None or identifier in shares or not MONEY.fullmatch(raw.strip()):
                self.add_error("manual", "Проверьте имена выбранных участников, повторы и формат сумм.")
                return data
            shares[identifier] = Decimal(raw.strip().replace(",", "."))
        if set(shares) != set(names.values()) or sum(shares.values()) != amount:
            self.add_error("manual", "Для каждого выбранного участника нужна доля. Их сумма должна совпасть с расходом.")
        else:
            data["shares"] = shares
        return data


class PollForm(forms.ModelForm):
    options = forms.CharField(
        label="Варианты ответа", max_length=1300, widget=forms.Textarea(attrs={"rows": 4}),
        help_text="От двух до десяти вариантов, каждый на новой строке.",
    )

    class Meta:
        model = Poll
        fields = ("question", "ends_at")
        widgets = {"ends_at": forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"})}

    def clean_ends_at(self):
        deadline = self.cleaned_data["ends_at"]
        if deadline <= timezone.now():
            raise forms.ValidationError("Выберите срок в будущем.")
        return deadline

    def clean_options(self):
        labels = [line.strip() for line in self.cleaned_data["options"].splitlines() if line.strip()]
        if not 2 <= len(labels) <= 10 or any(len(label) > 120 for label in labels):
            raise forms.ValidationError("Введите от двух до десяти вариантов длиной до 120 символов.")
        if len({label.casefold() for label in labels}) != len(labels):
            raise forms.ValidationError("Варианты должны отличаться.")
        return labels


class VoteForm(forms.Form):
    option = forms.ModelChoiceField(label="Вариант", queryset=PollOption.objects.none())

    def __init__(self, *args, poll, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["option"].queryset = poll.options.all()
        self.fields["option"].label_from_instance = lambda option: option.label
