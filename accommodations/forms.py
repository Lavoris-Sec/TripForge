from decimal import Decimal
from pathlib import Path

from django import forms

from providers.imports import MAX_BYTES, parse_listings


class ListingImportForm(forms.Form):
    file = forms.FileField(label="Предложения CSV или JSON")

    def clean_file(self):
        file = self.cleaned_data["file"]
        if file.size > MAX_BYTES:
            raise forms.ValidationError("Размер файла превышает 1 МиБ.")
        try:
            return parse_listings(file.read(MAX_BYTES + 1), Path(file.name).suffix)
        except ValueError as error:
            raise forms.ValidationError(str(error)) from error


class HousingSearchForm(forms.Form):
    demo = forms.BooleanField(label="Искать по демонстрационным данным", required=False)


class CoordinatesForm(forms.Form):
    latitude = forms.DecimalField(
        label="Широта", min_value=Decimal(-90), max_value=Decimal(90), decimal_places=6, max_digits=9,
    )
    longitude = forms.DecimalField(
        label="Долгота", min_value=Decimal(-180), max_value=Decimal(180), decimal_places=6, max_digits=9,
    )
