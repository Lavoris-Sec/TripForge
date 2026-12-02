from decimal import Decimal

from django import forms

from .models import HOUSING_CHOICES, BudgetMode, Preference, Trip


class TripForm(forms.ModelForm):
    housing_types = forms.MultipleChoiceField(
        label="Виды жилья", choices=HOUSING_CHOICES, required=False, widget=forms.CheckboxSelectMultiple,
        help_text="Оставьте поле пустым, чтобы рассматривать любые виды жилья.",
    )
    planned_guests = forms.IntegerField(label="Плановое число гостей", min_value=1, max_value=1000)
    budget = forms.DecimalField(label="Бюджет, BYN", min_value=Decimal(0), max_digits=10, decimal_places=2)
    housing_budget = forms.DecimalField(
        label="Бюджет жилья, BYN", min_value=Decimal(0), max_digits=10, decimal_places=2,
    )

    class Meta:
        model = Trip
        fields = (
            "title", "origin", "destination", "start_date", "end_date", "planned_guests",
            "budget_mode", "budget", "housing_budget", "transport", "housing_types",
            "max_distance_m", "interests",
        )
        widgets = {
            "start_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "end_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "interests": forms.Textarea(attrs={"rows": 3}),
        }

    def clean(self):
        data = super().clean()
        start, end = data.get("start_date"), data.get("end_date")
        if start is not None and end is not None and end <= start:
            self.add_error("end_date", "Дата выезда должна быть позже даты заезда.")
        budget, housing = data.get("budget"), data.get("housing_budget")
        if budget is not None and housing is not None and data.get("budget_mode"):
            total = budget
            if data["budget_mode"] == BudgetMode.PER_PERSON and data.get("planned_guests"):
                total *= data["planned_guests"]
            if housing > total:
                self.add_error("housing_budget", "Бюджет жилья превышает общий бюджет группы.")
        return data

    def clean_destination(self):
        destination = " ".join(self.cleaned_data["destination"].split())
        if any(character in destination for character in "<>"):
            raise forms.ValidationError("Укажите название города без угловых скобок.")
        return destination


class PreferenceForm(forms.ModelForm):
    housing_types = forms.MultipleChoiceField(
        label="Предпочтительные виды жилья", choices=HOUSING_CHOICES,
        required=False, widget=forms.CheckboxSelectMultiple,
    )
    personal_budget = forms.DecimalField(
        label="Личный бюджет, BYN", required=False,
        min_value=Decimal(0), max_digits=10, decimal_places=2,
    )

    class Meta:
        model = Preference
        fields = ("housing_types", "interests", "personal_budget")
        widgets = {"interests": forms.Textarea(attrs={"rows": 3})}
