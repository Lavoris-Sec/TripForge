import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from django import forms
from django.conf import settings

from providers.imports import MAX_BYTES, parse_listings
from providers.photos import allowed_photo
from trips.models import HOUSING_CHOICES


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


class ListingPhotoForm(forms.Form):
    photo_url = forms.URLField(label="Фото с разрешённого источника", required=False,
                               max_length=2048, assume_scheme="https")
    photo_permission = forms.BooleanField(label="Владелец фото разрешил встраивание", required=False)

    def clean(self):
        data = super().clean()
        if data.get("photo_url"):
            photo = allowed_photo(data["photo_url"], settings.TRIPFORGE_HOUSING_IMAGE_DOMAINS)
            if not photo or not data.get("photo_permission"):
                self.add_error("photo_url", "Нужны разрешение владельца и HTTPS-ссылка с разрешённого домена.")
            else:
                data["photo_url"] = photo
        return data


class VerifiedOfferForm(ListingPhotoForm):
    title = forms.CharField(label="Название объекта", max_length=200)
    source_url = forms.CharField(label="Ссылка на первоисточник", max_length=2048)
    type = forms.ChoiceField(label="Вид жилья", choices=HOUSING_CHOICES)
    address = forms.CharField(label="Адрес", max_length=200, required=False)
    latitude = forms.DecimalField(label="Широта", required=False, min_value=-90, max_value=90, decimal_places=6)
    longitude = forms.DecimalField(label="Долгота", required=False, min_value=-180, max_value=180, decimal_places=6)
    capacity = forms.IntegerField(label="Вместимость конкретного объекта", min_value=1, max_value=1000)
    price = forms.DecimalField(label="Цена, BYN", min_value=0, max_value=9999999, decimal_places=2)
    price_unit = forms.ChoiceField(label="За какой срок", choices=[("night", "За ночь"), ("stay", "За поездку")])
    price_from = forms.BooleanField(label="Цена от", required=False)
    fees = forms.DecimalField(label="Сборы, BYN", required=False, min_value=0, max_value=9999999, decimal_places=2)

    def __init__(self, *args, city, **kwargs):
        super().__init__(*args, **kwargs)
        self.city = city

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        photo = data["photo_url"]
        row = {**data, "city": self.city, "currency": "BYN", "source": "manual"}
        self.result = parse_listings(json.dumps([row], default=str).encode("utf-8"), ".json")
        if self.result.diagnostics:
            raise forms.ValidationError(self.result.diagnostics[0].message)
        if photo:
            self.result = replace(self.result, records=tuple(replace(item, photo_url=photo)
                                                              for item in self.result.records))
        return data
