from decimal import Decimal

from django import forms
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from core.form_fields import CalendarDateField
from itineraries.planning import HANDOVER_MINUTES
from itineraries.scheduling import minute
from providers.cities import split_endpoint
from providers.dadata import selected_point

from .models import HOUSING_CHOICES, BudgetMode, PipelineRun, Preference, Trip

PLANNING_FIELDS = (
    "planned_departure", "check_in_time", "check_out_time", "return_time", "fuel_distance_km",
    "fuel_consumption", "fuel_price", "car_count", "fuel_round_trip", "food_daily_rate", "food_days",
)


class TripForm(forms.ModelForm):
    origin_choice = forms.CharField(required=False, widget=forms.HiddenInput, max_length=2048)
    destination_choice = forms.CharField(required=False, widget=forms.HiddenInput, max_length=2048)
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
            "title", "origin", "origin_point", "destination", "destination_point", "start_date", "end_date", "planned_guests",
            "budget_mode", "budget", "housing_budget", "transport", "housing_types",
            "max_distance_m", "interests", *PLANNING_FIELDS,
        )
        widgets = {
            "interests": forms.Textarea(attrs={"rows": 3}),
            **{name: forms.TimeInput(format="%H:%M", attrs={"type": "time"}) for name in PLANNING_FIELDS[:4]},
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.verified_points = {}
        self.fields["car_count"].required = False
        self.fields["fuel_distance_km"].help_text = "Пустое поле берёт расстояние маршрута. Ручной пробег уже включает все участки."
        self.fields["food_days"].help_text = "Пустое поле учитывает все календарные дни поездки."
        today = timezone.localdate()
        if self.instance._state.adding or self.instance.start_date >= today:
            self.fields["start_date"].widget.attrs["min"] = today.isoformat()
        if self.instance._state.adding or self.instance.end_date >= today:
            self.fields["end_date"].widget.attrs["min"] = today.isoformat()
        self.fields["end_date"].widget.attrs["data-after"] = self["start_date"].id_for_label
        for role in ("origin", "destination"):
            self.fields[f"{role}_point"].help_text = "Необязательно. Улица и дом, учреждение, вокзал, гостиница или достопримечательность."
            if not self.instance._state.adding:
                city, point = self.instance.endpoint(role)
                self.initial[role] = city
                self.initial[f"{role}_point"] = point
            if settings.DADATA_API_KEY or settings.GEOAPIFY_API_KEY:
                url = reverse("trips:address_suggestions")
                self.fields[role].widget.attrs["data-suggest-url"] = url
                self.fields[f"{role}_point"].widget.attrs.update({
                    "data-suggest-url": url, "data-suggest-city": self[role].id_for_label,
                    "data-suggest-choice": self[f"{role}_choice"].id_for_label,
                })

    def clean(self):
        data = super().clean()
        editing = not self.instance._state.adding
        if editing:
            for field in ("origin_point", "destination_point", "interests"):
                if self.add_prefix(field) not in self.data:
                    data[field] = self.initial[field]
            if "_trip_form" not in self.data and self.add_prefix("housing_types") not in self.data:
                data["housing_types"] = self.initial["housing_types"]
        data["car_count"] = data.get("car_count") or self.instance.car_count
        # Older callers may omit the new optional controls entirely.
        for field in PLANNING_FIELDS:
            if self.add_prefix(field) not in self.data and field != "fuel_round_trip":
                data[field] = getattr(self.instance, field)
        if not any(self.add_prefix(field) in self.data for field in PLANNING_FIELDS):
            data["fuel_round_trip"] = self.instance.fuel_round_trip
        if (data.get("return_time") and data.get("check_out_time")
                and minute(data["return_time"]) - minute(data["check_out_time"]) < HANDOVER_MINUTES):
            self.add_error("return_time", f"Оставьте минимум {HANDOVER_MINUTES} минут на выселение перед выездом.")
        for role in ("origin", "destination"):
            if role not in data:
                continue
            city, inferred_point = split_endpoint(data[role])
            point_field = f"{role}_point"
            point = " ".join((data.get(point_field) or inferred_point).split())
            if not any(char.isalpha() for char in city) or any(char in city for char in "<>"):
                self.add_error(role, "Укажите город. Адрес или учреждение можно вписать в поле точки.")
            if any(char in point for char in "<>"):
                self.add_error(point_field, "Укажите точку без угловых скобок.")
            if role in data:
                data[role] = city
            if point_field not in self.errors:
                data[point_field] = point
            token = data.get(f"{role}_choice")
            if self.user and token and role in data and point_field in data:
                coordinates = selected_point(token, self.user.pk, city, point, with_source=True)
                if coordinates is not None:
                    self.verified_points[role] = coordinates
        start, end = data.get("start_date"), data.get("end_date")
        if start is not None and start < timezone.localdate() and (not editing or start != self.instance.start_date):
            self.add_error("start_date", "Дата начала должна быть сегодня или позже.")
        if end is not None and editing and end != self.instance.end_date and end < timezone.localdate():
            self.add_error("end_date", "Новая дата выезда должна быть сегодня или позже.")
        if start is not None and end is not None and end <= start:
            self.add_error("end_date", "Дата выезда должна быть позже даты заезда.")
        if start is not None and end is not None and end > start and data.get("food_days"):
            if data["food_days"] > (end - start).days + 1 and (not editing or "food_days" in self.changed_data
                                                                or start != self.instance.start_date
                                                                or end != self.instance.end_date):
                self.add_error("food_days", "Количество дней питания превышает длительность поездки.")
        budget, housing = data.get("budget"), data.get("housing_budget")
        if budget is not None and housing is not None and data.get("budget_mode"):
            total = budget
            if data["budget_mode"] == BudgetMode.PER_PERSON:
                total = budget * data["planned_guests"] if "planned_guests" in data else None
            if total is not None and housing > total:
                self.add_error("housing_budget", "Бюджет жилья превышает общий бюджет группы.")
        return data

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
