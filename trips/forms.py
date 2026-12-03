from decimal import Decimal

from django import forms
from django.utils import timezone

from core.form_fields import CalendarDateField

from .models import HOUSING_CHOICES, BudgetMode, PipelineRun, Preference, Trip


class TripForm(forms.ModelForm):
    start_date = CalendarDateField(label="Дата заезда")
    end_date = CalendarDateField(label="Дата выезда")
    max_distance_m = forms.IntegerField(
        label="Максимум между объектами, м", min_value=0, max_value=2_147_483_647, initial=1500,
    )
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
            "interests": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance._state.adding:
            today = timezone.localdate().isoformat()
            self.fields["start_date"].widget.attrs["min"] = today
            self.fields["end_date"].widget.attrs["min"] = today
        self.fields["end_date"].widget.attrs["data-after"] = self["start_date"].id_for_label

    def clean(self):
        data = super().clean()
        start, end = data.get("start_date"), data.get("end_date")
        if start is not None and self.instance._state.adding and start < timezone.localdate():
            self.add_error("start_date", "Для новой поездки дата начала должна быть сегодня или позже.")
        if start is not None and end is not None and end <= start:
            self.add_error("end_date", "Дата выезда должна быть позже даты заезда.")
        budget, housing = data.get("budget"), data.get("housing_budget")
        if budget is not None and housing is not None and data.get("budget_mode"):
            total = budget
            if data["budget_mode"] == BudgetMode.PER_PERSON:
                total = budget * data["planned_guests"] if "planned_guests" in data else None
            if total is not None and housing > total:
                self.add_error("housing_budget", "Бюджет жилья превышает общий бюджет группы.")
        return data

    def clean_destination(self):
        destination = " ".join(self.cleaned_data["destination"].split())
        if any(character in destination for character in "<>"):
            raise forms.ValidationError("Укажите название города без угловых скобок.")
        return destination


class TripDescriptionForm(forms.Form):
    description = forms.CharField(label="Описание поездки", max_length=2000, widget=forms.Textarea(attrs={"rows": 6}))


class HousingModeForm(forms.Form):
    search_mode = forms.ChoiceField(label="Режим поиска жилья", choices=PipelineRun.Mode.choices,
                                   initial=PipelineRun.Mode.BALANCED, required=False)

    def clean_search_mode(self):
        return self.cleaned_data["search_mode"] or PipelineRun.Mode.BALANCED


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
