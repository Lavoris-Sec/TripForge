"""Calendar inputs shared by trip, itinerary and expense forms."""

import re

from django import forms
from django.core.exceptions import ValidationError


class CalendarDateField(forms.DateField):
    widget = forms.DateInput(attrs={"type": "date", "max": "9999-12-31"}, format="%Y-%m-%d")
    default_error_messages = {"invalid": "Введите корректную дату с четырёхзначным годом."}

    def to_python(self, value):
        if isinstance(value, str) and value and not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValidationError(self.error_messages["invalid"], code="invalid")
        return super().to_python(value)


class CalendarDateTimeField(forms.DateTimeField):
    widget = forms.DateTimeInput(
        attrs={"type": "datetime-local", "max": "9999-12-31T23:59"}, format="%Y-%m-%dT%H:%M",
    )
    default_error_messages = {"invalid": "Введите корректные дату и время с четырёхзначным годом."}

    def to_python(self, value):
        if isinstance(value, str) and value and not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}", value,
        ):
            raise ValidationError(self.error_messages["invalid"], code="invalid")
        return super().to_python(value)
