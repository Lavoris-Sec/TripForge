from urllib.parse import urlsplit

from django import forms

from core.form_fields import CalendarDateField, CalendarDateTimeField
from providers.imports import public_url

from .models import Deal, ItineraryDay, ItineraryStop, Journey, Place


def check_point(form, data, latitude, longitude):
    lat, lon = data.get(latitude), data.get(longitude)
    if (lat is None) != (lon is None):
        form.add_error(latitude, "Введите широту и долготу вместе.")
    if lat is not None and not -90 <= lat <= 90:
        form.add_error(latitude, "Допустимая широта от −90 до 90.")
    if lon is not None and not -180 <= lon <= 180:
        form.add_error(longitude, "Допустимая долгота от −180 до 180.")


def checked_url(value):
    try:
        return public_url(value) if value else ""
    except ValueError as error:
        raise forms.ValidationError(str(error)) from error


class JourneyForm(forms.ModelForm):
    departure = CalendarDateTimeField(label="Дата и время отправления", required=False)
    arrival = CalendarDateTimeField(label="Дата и время прибытия", required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["arrival"].widget.attrs["data-after"] = self["departure"].id_for_label

    class Meta:
        model = Journey
        fields = (
            "origin_latitude", "origin_longitude", "destination_latitude", "destination_longitude",
            "departure", "arrival", "ticket_url", "notes",
        )
        labels = {
            "origin_latitude": "Широта отправления", "origin_longitude": "Долгота отправления",
            "destination_latitude": "Широта назначения", "destination_longitude": "Долгота назначения",
            "departure": "Дата и время отправления", "arrival": "Дата и время прибытия",
            "ticket_url": "Ссылка на расписание или билеты", "notes": "Заметки",
        }

    def clean(self):
        data = super().clean()
        check_point(self, data, "origin_latitude", "origin_longitude")
        check_point(self, data, "destination_latitude", "destination_longitude")
        departure, arrival = data.get("departure"), data.get("arrival")
        if departure and arrival and arrival <= departure:
            self.add_error("arrival", "Прибытие должно быть позже отправления.")
        return data

    def clean_ticket_url(self):
        return checked_url(self.cleaned_data["ticket_url"])


class PlaceForm(forms.ModelForm):
    visit_minutes = forms.IntegerField(label="Время посещения, мин", min_value=1, max_value=720, initial=60)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["open_until"].widget.attrs["data-after"] = self["open_from"].id_for_label

    class Meta:
        model = Place
        fields = (
            "name", "category", "address", "latitude", "longitude",
            "open_from", "open_until", "visit_minutes", "cost", "source_url",
        )
        labels = {
            "name": "Название", "category": "Категория", "address": "Адрес",
            "latitude": "Широта", "longitude": "Долгота", "open_from": "Открывается",
            "open_until": "Закрывается", "cost": "Оценка стоимости посещения для группы, BYN",
            "source_url": "Ссылка на источник",
        }
        widgets = {field: forms.TimeInput(format="%H:%M", attrs={"type": "time"}) for field in ("open_from", "open_until")}

    def clean(self):
        data = super().clean()
        check_point(self, data, "latitude", "longitude")
        opening, closing = data.get("open_from"), data.get("open_until")
        if (opening is None) != (closing is None) or (opening and closing and closing <= opening):
            self.add_error("open_until", "Укажите обе границы в пределах одного дня или оставьте обе пустыми.")
        if data.get("cost") is not None and data["cost"] < 0:
            self.add_error("cost", "Стоимость должна быть неотрицательной.")
        return data

    def clean_source_url(self):
        return checked_url(self.cleaned_data["source_url"])


class DealForm(forms.ModelForm):
    valid_from = CalendarDateField(label="Действует с", required=False)
    valid_until = CalendarDateField(label="Действует до", required=False)

    class Meta:
        model = Deal
        fields = ("title", "source_url", "price", "valid_from", "valid_until", "terms")
        labels = {
            "title": "Акция", "source_url": "Ссылка Slivki", "price": "Цена, BYN",
            "valid_until": "Действует до", "terms": "Условия из источника",
        }

    def clean_source_url(self):
        value = checked_url(self.cleaned_data["source_url"])
        domain = urlsplit(value).hostname
        if not domain or not (domain == "slivki.by" or domain.endswith(".slivki.by")):
            raise forms.ValidationError("Укажите ссылку на slivki.by.")
        return value

    def clean_price(self):
        value = self.cleaned_data["price"]
        if value is not None and value < 0:
            raise forms.ValidationError("Цена должна быть неотрицательной.")
        return value

    def clean(self):
        data = super().clean()
        if data.get("valid_from") and data.get("valid_until") and data["valid_from"] > data["valid_until"]:
            self.add_error("valid_until", "Акция не может закончиться до даты начала.")
        return data


class DayForm(forms.ModelForm):
    date = CalendarDateField(label="День")

    class Meta:
        model = ItineraryDay
        fields = ("date", "start_time", "end_time", "budget")
        labels = {"date": "День", "start_time": "Начало", "end_time": "Конец", "budget": "Бюджет дня, BYN"}
        widgets = {
            **{field: forms.TimeInput(format="%H:%M", attrs={"type": "time"}) for field in ("start_time", "end_time")},
        }

    def __init__(self, *args, trip, **kwargs):
        self.trip = trip
        super().__init__(*args, **kwargs)
        self.fields["date"].widget.attrs.update(min=trip.start_date.isoformat(), max=trip.end_date.isoformat())
        self.fields["end_time"].widget.attrs["data-after"] = self["start_time"].id_for_label

    def clean(self):
        data = super().clean()
        day = data.get("date")
        start, end = data.get("start_time"), data.get("end_time")
        if day and not self.trip.start_date <= day <= self.trip.end_date:
            self.add_error("date", "Выберите день в пределах поездки.")
        if start is not None and end is not None and end <= start:
            self.add_error("end_time", "Окончание дня должно быть позже начала.")
        if data.get("budget") is not None and data["budget"] < 0:
            self.add_error("budget", "Бюджет должен быть неотрицательным.")
        return data


class StopForm(forms.ModelForm):
    minutes = forms.IntegerField(label="Продолжительность, мин", min_value=1, max_value=720)

    class Meta:
        model = ItineraryStop
        fields = ("place", "start_time", "minutes")
        labels = {"place": "Место", "start_time": "Начало посещения"}
        widgets = {"start_time": forms.TimeInput(format="%H:%M", attrs={"type": "time"})}

    def __init__(self, *args, trip, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["place"].queryset = trip.places.all()
